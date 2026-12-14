"""Exercise the Chat permission boundary and reopen native persistent settings."""
import asyncio
from dataclasses import replace
import os
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from radhouse.chat import connections, workspace
from radhouse.chat.app import create_app
from runtime.hermes import connection_host
from tests.test_connections import HEADERS, OwnerAuth
from tests.test_document_bridge import context, stack, token


def test_scope_never_derived_from_quoted_text_or_path():
    for msg in ("Can it configure plugin demo?", "Read this:\nConfigure plugin demo x", "/plugin ../demo",
                "/plugin demo/path", "/skill demo", "Please configure plugin ../demo x"):
        assert workspace.plugin_request(msg) is None
    for msg in ("/plugin demo", "/plugin demo change things", "Configure plugin demo", "Configure plugin demo inspect"):
        assert workspace.plugin_request(msg) == {"name": "demo", "save": False}
    assert workspace.plugin_request("Configure plugin demo to use metric units") == {"name": "demo", "save": True}


@pytest.mark.parametrize("role,command,outcome", [
    ("operator", "Configure plugin demo to use metric units", "denied"),
    ("admin", "/plugin demo", "inspect"),
    ("admin", "Configure plugin demo to use metric units", "save"),
    ("admin", "What happens if I say Configure plugin demo?", "ordinary"),
    ("admin", "Configure plugin advanced-delegation to add fast", "route"),
])
def test_owner_chat_to_setup_socket(stack, monkeypatch, role, command, outcome):
    service, runtime, bridge, _ = stack
    auth = OwnerAuth()
    auth.role = role
    caps = replace(runtime.client.capabilities(), agent_files=True, tools=("radhouse_plugin_settings",))
    monkeypatch.setattr(runtime.client, "capabilities", lambda: caps)
    monkeypatch.setenv("RADHOUSE_AGENT_PLUGIN_SETTINGS", "1")
    calls = []
    def native(body, items):
        calls.append(body)
        if body["edit"]["action"] == "inspect":
            return dict(plugin=body["name"], revision="a"*24, fields={})
        return dict(plugin=body["name"], state="saved", key=body["edit"]["key"])
    setup = connection_host.Setup(None, SimpleNamespace(items=[]), settings=native)
    def exchange(sock, body, **_):
        assert sock == "private"
        if body["op"] == "skill_list":
            return {"skills": []}
        return asyncio.run(setup.dispatch(body))
    monkeypatch.setattr(connections, "exchange", exchange)
    models = [{"available": True, "provider": "demo", "id": "model"}]
    app = create_app(auth, service, admin=object(), documents=bridge, connection_socket="private",
                     inference=SimpleNamespace(options=lambda: dict(models=models)))
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                cookies={"radhouse_session": "synthetic-cookie"}, base_url="http://127.0.0.1") as client:
            sent = await client.post("/chat/messages", headers=HEADERS, json={"text":command,"request_id":str(uuid4())})
            if outcome == "denied":
                assert sent.status_code == 403 and not calls and not runtime.requests
                return
            assert sent.status_code == 200, sent.text
            if outcome == "ordinary":
                assert "radhouse_plugin_settings" not in runtime.requests[-1]["allowed_tools"]
                return
            assert "radhouse_plugin_settings" in runtime.requests[-1]["allowed_tools"]
            fields = context(runtime).model_dump(include={"run_id", "session_id", "dispatch_key"})
            async def post(data, **extra):
                return await client.post("/internal/documents/plugin_settings",
                    headers={"Authorization": "Bearer " + token(runtime)}, json={**fields, "edit":data, **extra})
            read = {"action":"inspect"}
            assert (await post(read, run_id="other")).status_code == 403
            assert (await post(dict(read, name="other"))).status_code == 422
            rev = (await post(read)).json()["revision"]
            save = dict(action="save", revision=rev, key="units", value="metric")
            if outcome == "inspect":
                assert (await post(save)).json()["error"] == "explicit_configuration_required"
                assert len(calls) == 1
                return
            if outcome == "route":
                save.update(key="route", value={"name":"fast","description":"Quick tasks","provider":"demo","model":"bad"})
                assert (await post(save)).json()["error"] == "model_unavailable"
                save["value"]["model"] = "model"
            assert (await post(save)).json()["state"] == "saved"
            assert all(item["name"] == ("advanced-delegation" if outcome == "route" else "demo") for item in calls)
            assert setup.needs_reload
            monkeypatch.setenv("RADHOUSE_PLUGIN_MANAGEMENT", "0")
            assert (await post(save)).status_code == 403
            assert len(calls) == 2
    asyncio.run(exercise())


def test_real_hermes_config_persists_between_processes(tmp_path):
    source = os.environ.get("RADHOUSE_TEST_HERMES_SOURCE")
    if not source:
        pytest.skip("Requires pinned Hermes source")
    home = tmp_path.resolve()
    source_code = r"""
import json,os
from pathlib import Path
from runtime.hermes.plugin_settings import handle,_ROUTE_PIN
from hermes_cli import config
from hermes_cli.plugins_settings.fields import plugin_settings_fields
home=Path(os.environ["HERMES_HOME"])
key="fixture"
p=home/"plugins"/key
directory=home/"plugins"/"advanced-delegation"
pins={key:"a"*40,"advanced-delegation":_ROUTE_PIN}
rows=[dict(name=k,sha=v,repo="https://github.com/example/synthetic",tier="official",tools=[],hooks=[]) for k,v in pins.items()]
def run(name,action="inspect",**args):
    return handle({"name":name,"edit":{"action":action,**args}},rows)
def save(name,field,value,**kw):
    revision=kw.get("revision") or run(name)["revision"]
    return run(name,"save",key=field,value=value,revision=revision)
ad="advanced-delegation"
if os.environ['PHASE']=="save":
    p.mkdir(parents=True)
    directory.mkdir()
    (home/'config.yaml').write_text("plugins:\n  enabled: [radhouse, fixture, advanced-delegation]\n  entries:\n    fixture:\n      settings:\n        token: do-not-return\n        other: preserved\n")
    (home/'plugins/.install-metadata.json').write_text(json.dumps({
      r["name"]:dict(revision=r["sha"],catalog=dict(r,pin=r["sha"]),pinned=True) for r in rows}))
    (directory/"plugin.yaml").write_text("name: advanced-delegation\n")
    (p/"plugin.yaml").write_text("name: fixture\nconfig_schema:\n  units: {type: str, choices: [metric, imperial]}\n  retries: {type: int, minimum: 0, maximum: 5}\n  token: {type: secret}\n  endpoint: {type: str}\n  verbose: {type: bool}\n")
    (p/"__init__.py").write_text("raise AssertionError('must never execute')")
    result=run(key)
    assert set(result["fields"])=={"units","retries","verbose"} and "do-not-return" not in str(result),result
    assert save(key,"units","metric")["state"]=="saved"
    assert save(key,"units","imperial",revision=result["revision"])["error"]=="stale_plugin_settings"
    for k,v in [("unknown",1),("units","other"),("token","bad"),("endpoint","new"),("retries",2.3),("retries",90),("verbose",1),("security.allow",True)]:
        assert "error" in save(key,k,v),(k,v)
    assert save(key,"verbose",True)["state"]=="saved"
    assert save(key,"retries",3)["state"]=="saved"
    route=dict(name="fast",description="Short tasks",provider="openai",model="fixture-model")
    for k,v in [("route",dict(route,api_key="bad")),("route",dict(route,base_url="other")),("backend","profile_routes"),("default","missing")]:
        assert "error" in save(ad,k,v)
    assert save(ad,"route",route)["state"]=="saved"
    assert save(ad,"default","fast")["state"]=="saved"
    assert save(ad,"backend","model_map")["state"]=="saved"
else:
    values={f["key"]:f.get("value") for f in plugin_settings_fields(key,p)}
    assert values["verbose"] is True and values["retries"]==3 and values["units"]=="metric"
    state=config.read_user_config_raw()["plugins"]["entries"][key]["settings"]
    assert state["token"]=="do-not-return" and state["other"]=="preserved"
    delegation=run(ad)["delegation"]
    assert delegation["backend"]=="model_map" and delegation["default"]=="fast"
    assert delegation["routes"]==[dict(name="fast",provider="openai",model="fixture-model")]
    assert "error" in run("radhouse")
    rows[0]["sha"]="b"*40
    assert "error" in run(key)
    print("Native plugin configuration survived a new process")
"""
    for phase in ("save", "reopen"):
        env = dict(os.environ, HOME=str(home), HERMES_HOME=str(home / "profile"), PYTHONPATH=source, PHASE=phase)
        subprocess.run([sys.executable, "-B", "-c", source_code], env=env, timeout=35, check=True)
