"""Owner authorization, device prompts and one-message plugin permissions."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from radhouse.chat import connections
from radhouse.chat.app import create_app
from radhouse.chat.service import ChatService
from radhouse.chat.store import ChatStore
from runtime.hermes import connection_host as host
from runtime.hermes import providers
from tests.test_minimal_chat import SyntheticAuth, SyntheticHermes


PIN = "a" * 40
GRANT = f"weather@{PIN}:weather_lookup"
HEADERS = {"origin": "http://127.0.0.1", "x-radhouse-csrf": "synthetic-csrf"}
BINDING = "a" * 64


class OwnerAuth(SyntheticAuth):
    role = "admin"
    recent = True

    def management_role(self, session):
        return self.role

    def session(self, request):
        when = datetime.now(timezone.utc) + timedelta(minutes=5 if self.recent else -5)
        return replace(super().session(request), assurance_until=when)


@pytest.fixture
def client(tmp_path, monkeypatch):
    auth, engine = OwnerAuth(), SyntheticHermes()
    svc = ChatService(ChatStore(tmp_path / "chat.db"), engine.client, owner_id="alice")
    capability = engine.client.capabilities()
    monkeypatch.setattr(engine.client, "capabilities", lambda: replace(capability, allowed_tools=True))
    app = create_app(auth, svc, admin=object(), connection_socket="/synthetic/setup.sock")
    with TestClient(app, base_url="http://127.0.0.1") as web:
        web.cookies.set("radhouse_session", "synthetic-cookie")
        yield web, auth, engine, svc
    engine.client.close()


def test_setup_requires_owner_admin_recent_auth_and_csrf(client, monkeypatch):
    web, auth, _, _ = client
    sent = []
    def call(_, data):
        sent.append(data)
        return {"state": "starting", "id": "c" * 32, "extra": "must-not-leak"}
    monkeypatch.setattr(connections, "exchange", call)
    body = {"name": "openai", "key": "synthetic-secret"}
    url = "/connections/connect"
    auth.role = "operator"
    assert web.post(url, headers=HEADERS, json=body).status_code == 403
    assert web.get("/connections/marketplace").status_code == 403
    auth.role = "admin"
    assert web.post(url, json=body).status_code == 403
    auth.recent = False
    assert web.post(url, headers=HEADERS, json=body).json()["error"] == "reauthentication_required"
    auth.recent = True
    for bad in ({"name":"chatgpt","key":"synthetic-secret"}, {"name":"other"},
                {**body, "model":"--help;unsafe"}, {**body, "key":"synthetic\nmalformed"},
                {**body, "site":"https://example.invalid"}):
        resp = web.post(url, headers=HEADERS, json=bad)
        assert resp.status_code == 422 and "synthetic" not in resp.text
    assert not sent
    resp = web.post(url, headers=HEADERS, json=body)
    assert resp.status_code == 200 and resp.json()["state"] == "starting"
    assert "synthetic" not in resp.text and "extra" not in resp.text
    assert sent[0]["binding"] != "synthetic-cookie" and len(sent[0]["binding"]) == 64
    assert resp.headers["cache-control"] == "no-store"
    auth.active = False
    assert web.get("/connections/status").status_code == 401


def test_marketplace_is_inert_and_constrained(client, monkeypatch):
    web, *_ = client
    row = {"name":"weather", "description":"Weather <script>", "sha":PIN, "tier":"community",
           "version":"1", "category":"tools", "repo":"https://github.com/example/review",
           "tools":["weather_lookup"], "requires_env":[], "hooks":[], "middleware":[]}
    def call(_, data):
        assert data["op"] == "catalog" and data["query"] == "weather" and data["offset"] == 0
        return {"items":[row], "total":1}
    monkeypatch.setattr(connections, "exchange", call)
    url = "/connections/marketplace?query=weather"
    assert web.get(url).json()["items"] == [row]
    for field, value in (("name", "bad;command"),("sha","main"),("repo","javascript:invalid")):
        old = row[field]
        row[field] = value
        assert web.get(url).status_code == 503
        row[field] = old
    assert web.post("/connections/marketplace/install", headers=HEADERS, json={}).status_code == 404


def test_grant_is_bounded_by_host_and_frozen_for_one_message(client, monkeypatch):
    web, _, engine, svc = client
    offered = {"grants":[GRANT]}
    monkeypatch.setattr(connections,"exchange",lambda *_: offered)
    post = lambda d: web.post("/chat/messages", headers=HEADERS, json=d)
    turn = {"text":"Weather?", "request_id":str(uuid4()), "plugin_grant":GRANT}
    assert post(turn).status_code == 409
    monkeypatch.setenv("RADHOUSE_PLUGIN_GRANTS", GRANT)
    assert web.get("/connections/grants").json() == offered
    assert post({**turn,"plugin_grant":GRANT.replace("weather_lookup","terminal")}).status_code == 409
    assert post(turn).status_code == 200
    assert engine.requests[0][1]["allowed_tools"] == ["weather_lookup"]
    assert post({**turn,"plugin_grant":None}).status_code == 409
    assert len(engine.requests) == 1
    engine.status = "completed"
    svc.poll("alice")
    assert post({"text":"Again?", "request_id":str(uuid4())}).status_code == 200
    assert engine.requests[-1][1].get("disable_tools") is True
    offered["grants"] = []
    assert post({**turn,"request_id":str(uuid4())}).status_code == 409


def test_real_device_prompt_parser_and_cancellation(tmp_path, monkeypatch):
    cli = tmp_path / "hermes"
    cli.write_text("#!/bin/sh\n"
                   "printf '     \\033[94mhttps://auth.openai.com/codex/device\\033[0m\\n'\n"
                   "printf '  2. Enter this code:\\n     \\033[94mABCD-1234\\033[0m\\n'\n"
                   "echo private-output\n"
                   "exec sleep 30\n")
    cli.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path)+":"+os.environ["PATH"])
    monkeypatch.setattr(providers,"preflight",lambda *_:None)
    monkeypatch.setattr(providers,"status",lambda: {})
    monkeypatch.setattr(providers,"local_servers",lambda: [])
    async def run():
        setup = host.Setup(providers,host.Catalog([]))
        body = {"op":"connect","binding":BINDING,"name":"chatgpt"}
        job = await setup.dispatch(body)
        for _ in range(100):
            await asyncio.sleep(.01)
            if setup.result.get("code"):
                break
        poll = {"id":job["id"],"op":"poll","binding":BINDING}
        current = await setup.dispatch({"op":"status","binding":BINDING})
        assert current["pending_device"] == job["id"] and "code" not in current
        assert "pending_device" not in await setup.dispatch({"op":"status","binding":"b"*64})
        assert (await setup.dispatch(body))["error"] == "setup_in_progress"
        assert (await setup.dispatch({**poll, "binding":"b"*64}))["error"] == "setup_not_found"
        assert await setup.dispatch(poll) == {**job,"state":"waiting","code":"ABCD-1234"}
        assert await setup.dispatch({**poll,"op":"cancel"}) == {**job,"state":"cancelled"}
        assert setup.task.cancelled()
        assert setup.result == {**job, "state": "cancelled"}
    asyncio.run(run())


def test_setup_task_cancellation_propagates_cancelled_error_and_cleans_up():
    async def run():
        started = asyncio.Event()
        async def login(name, args, emit, receive):
            emit({"url": "https://example.invalid/auth", "callback": True, "code": "ABCD-1234"})
            started.set()
            await asyncio.Future()
        fake = SimpleNamespace(CONNECTIONS=providers.CONNECTIONS, preflight=lambda *_: None,
                               auth_command=providers.auth_command, activate=lambda *_: None)
        setup = host.Setup(fake, host.Catalog([]), login=login)
        job = await setup.dispatch({"op": "connect", "name": "google-ultra", "binding": BINDING})
        await asyncio.wait_for(started.wait(), 2)
        assert setup.callback is not None
        assert setup.result["code"] == "ABCD-1234"
        task = setup.task
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
        assert setup.result == {**job, "state": "cancelled"}
        assert setup.callback is None
    asyncio.run(run())


@pytest.mark.parametrize("succeed", [True, False])
def test_setup_never_relays_cli_output_or_activates_after_failure(succeed):
    saved = []
    async def auth(name, command, key, issue):
        assert key and key not in command
        if not succeed:
            raise RuntimeError("private upstream failure")
    fake = SimpleNamespace(CONNECTIONS=providers.CONNECTIONS, preflight=lambda *_:None,
                           auth_command=providers.auth_command, activate=lambda *pair:saved.append(pair))
    async def run():
        setup = host.Setup(fake, host.Catalog([]), auth)
        job = await setup.dispatch({"op":"connect","name":"gemini","binding":BINDING,"key":"example-key"})
        await setup.task
        result = await setup.dispatch({"op":"poll","binding":BINDING,"id":job["id"]})
        assert result == {**job,"state":"saved" if succeed else "failed"}
        assert bool(saved) is succeed
        assert "example-key" not in json.dumps(result)
    asyncio.run(run())


def test_pinned_mutations_require_fresh_owner_and_explicit_consent(client, monkeypatch):
    web, auth, _, _ = client
    sent = []
    def call(_, data):
        sent.append(data)
        return {"state": "starting", "id": "f"*32}
    monkeypatch.setattr(connections, "exchange", call)
    body = {"action":"install","name":"weather","sha":PIN,"reviewed":True}
    path = "/connections/plugins"
    post = lambda data: web.post(path,json=data,headers=HEADERS)
    assert web.post(path,json=body).status_code==403
    auth.role="operator"
    assert post(body).status_code==403
    auth.role="admin"
    auth.recent=False
    assert post(body).status_code==403
    auth.recent=True
    for bad in ({"action":"exec"}, {"reviewed":False}, {"name":"../unsafe"}, {"url":"https://example.invalid"},
                {"sha":"main"}, {"name":"github-copilot"}):
        assert post({**body,**bad}).status_code==422
    monkeypatch.setenv("RADHOUSE_PLUGIN_MANAGEMENT","0")
    assert post(body).status_code==403 and not sent
    monkeypatch.setenv("RADHOUSE_PLUGIN_MANAGEMENT","1")
    assert post(body).status_code==200
    assert sent[0]["op"]=="plugin" and sent[0]["sha"]==PIN
    assert post({**body,"name":"github-copilot","provider_consent":True}).status_code==200


def test_permission_record_and_host_limit(client, monkeypatch):
    web,auth,engine,svc = client
    monkeypatch.delenv("RADHOUSE_PLUGIN_GRANTS",raising=False)
    monkeypatch.setenv("RADHOUSE_PLUGIN_MANAGEMENT","1")
    enabled = [GRANT]
    def check(_, body):
        if body["op"]=="plugin":
            return {"state":"starting","id":"f"*32}
        return {"grants":enabled}
    monkeypatch.setattr(connections,"exchange",check)
    url="/connections/permissions"
    post = lambda allow: web.post(url,json={"grant":GRANT,"allow":allow},headers=HEADERS)
    assert not svc.plugin_grants()
    auth.recent=False
    assert post(True).status_code==403
    auth.recent=True
    assert post(True).json()=={"grants":[GRANT]}
    assert svc.plugin_grants()==[GRANT]
    assert svc.store.path.with_suffix(".plugin-tools").stat().st_mode & 0o777==0o600
    enabled.clear()
    assert not svc.plugin_grants() and post(True).status_code==409
    assert post(False).json()=={"grants":[]}
    enabled.append(GRANT)
    assert post(True).status_code==200
    assert web.post("/connections/plugins",headers=HEADERS,json={"action":"disable","name":"weather",
                      "sha":PIN,"reviewed":True}).status_code==200
    assert not svc.plugin_grants()
    monkeypatch.setenv("RADHOUSE_PLUGIN_GRANTS",GRANT)
    assert post(False).status_code==403
    assert svc.plugin_grants()==[GRANT]


def test_worker_rechecks_pin_and_never_runs_unknown_plugin(client,monkeypatch,tmp_path):
    calls = []
    row={"name":"weather","sha":PIN}
    async def change(*args): calls.append(args)
    async def reload(): calls.append("reloaded")
    monkeypatch.setenv("HERMES_HOME",str(tmp_path))
    async def exercise():
        setup=host.Setup(None,host.Catalog([row]),installed=lambda *_:{"weather":"installed"},
                         change=change,restart=reload)
        body={"op":"plugin","name":"weather","action":"enable","sha":PIN,"binding":BINDING}
        for delta in ({"sha":"b"*40},{"name":"unknown"},{"action":"exec"},{"action":"install"}):
            assert "error" in await setup.dispatch({**body,**delta})
        assert not calls
        job=await setup.dispatch(body)
        assert (await setup.dispatch(body))["error"]=="setup_in_progress"
        await setup.task
        assert setup.result=={**job,"state":"saved"}
        assert calls==[("enable","weather",PIN),"reloaded"]
    asyncio.run(exercise())


def test_copilot_can_only_be_disabled_after_switching_the_default(client, monkeypatch, tmp_path):
    web, *_ = client
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    name = "github-copilot"
    body = {"name": name, "action": "disable", "sha": PIN, "reviewed": True}
    calls = []

    async def change(*args):
        calls.append(args)

    async def exercise():
        providers.activate("copilot", "gpt-5.4")
        setup = host.Setup(providers, host.Catalog([{"name": name, "sha": PIN}]),
                           installed=lambda *_: {name: "enabled"}, change=change)
        request = {"op": "plugin", **body, "binding": BINDING}
        error = await setup.dispatch(request)
        assert error == {"error": "plugin_is_default_provider"}
        assert not calls and setup.task is None
        providers.activate("gemini", "gemini-4-hydrogen")
        assert (await setup.dispatch(request))["state"] == "starting"
        await setup.task
        assert calls == [("disable", name, PIN)]
        return error

    (tmp_path / "config.yaml").write_text("{}")
    error = asyncio.run(exercise())
    monkeypatch.setattr(connections, "exchange", lambda *_: error)
    response = web.post("/connections/plugins", headers=HEADERS, json=body)
    assert response.status_code == 409 and response.json() == error


@pytest.mark.parametrize("path", ["/connections/local/models", "/connections/local"])
def test_local_setup_is_owner_only_and_redacted(client, monkeypatch, path):
    web, auth, _, _ = client
    address = "http://192.168.1.50:11434/v1"
    body = {"address": address, "key": "synthetic-key"}
    if path.endswith("/local"):
        body["model"] = "qwen:7b"
    sent = []
    def call(_, payload):
        sent.append(payload)
        return {"address": address, "models": ["qwen:7b"], "provider": "custom:rh-local-" + "a"*16,
                "model": "qwen:7b", "key": body["key"]}
    monkeypatch.setattr(connections, "exchange", call)
    assert web.post(path, json=body).status_code == 403
    auth.role = "operator"
    assert web.post(path, headers=HEADERS, json=body).status_code == 403
    auth.role, auth.recent = "admin", False
    assert web.post(path, headers=HEADERS, json=body).json()["error"] == "reauthentication_required"
    auth.recent = True
    invalid = web.post(path, headers=HEADERS, json={**body, "override": True})
    assert invalid.status_code == 422 and body["key"] not in invalid.text
    assert not sent
    response = web.post(path, headers=HEADERS, json=body)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert sent[0]["key"] == body["key"] and body["key"] not in response.text


@pytest.mark.parametrize("address", [
    "http://127.0.0.1:11434", "http://localhost:11434", "http://192.168.0.1:22",
    "http://169.254.169.254:9999", "https://public.example", "http://1.1.1.1:11434",
    "http://192.168.1.1:65536", "http://10.1.1.2:8000/other", "https://10.1.1.2?q=1",
    "http://user@10.0.0.1:8000", "http://[::1]:8000", "file:///etc/hosts",
    "http://192.168.1.12:11434#frag", "http://10.0.0.1:8000/v1/../admin",
])
def test_only_model_bases_on_private_networks(address):
    with pytest.raises(ValueError, match="local_address"):
        providers.local_url(address)


def test_local_routes_persist_recheck_and_never_retarget_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    path = tmp_path / "config.yaml"
    path.write_text("model: {provider: auto, default: old}\nfallback_providers: [other]\n")
    setup = host.Setup(providers, host.Catalog([]))
    calls = []
    models = ["owner/model:7b", "other"]
    async def probe(api, url, key):
        calls.append((url, key))
        return list(models), False
    monkeypatch.setattr(host, "discover", probe)
    url = "http://192.168.1.20:11434/v1"
    body = dict(binding=BINDING, address=url + "/models", key="synthetic-key")
    def send(op, **kwargs):
        return asyncio.run(setup.dispatch({**body, "op": op, **kwargs}))
    assert send("local_models") == {"address": url, "models": models}
    assert providers.status()["provider"] is None
    assert send("local", model="missing") == {"error": "local_changed"}
    first = send("local", model=models[0])
    assert providers.status() == first and path.stat().st_mode & 0o777 == 0o600
    assert providers._read()["fallback_providers"] == []
    saved = first["provider"]
    assert "synthetic" not in json.dumps(send("status"))
    assert send("status")["local_servers"][0]["requires_key"]
    assert send("local_models", saved=saved, key="")["models"] == models
    assert calls[-1] == (url, "synthetic-key")
    second = "http://host.docker.internal:1234"
    previous = len(calls)
    assert send("local_models", saved=saved, key="", address=second) == {"error": "local_address"}
    assert len(calls) == previous
    models.remove("owner/model:7b")
    assert send("local", model=first["model"]) == {"error": "local_changed"}
    assert providers.status() == first
    assert send("local", address=second, key="", model="other")["provider"] != saved
    assert len(providers.local_servers()) == 2
    assert providers.activate("gemini", "gemini-4-hydrogen") == providers.status()
    assert send("local", saved=saved, key="", model="other")["provider"] == saved
    assert calls[-1] == (url, "synthetic-key")


def test_local_probe_rejects_redirects_bad_ids_and_large_responses(monkeypatch):
    import httpx

    client = httpx.AsyncClient
    url = "http://10.1.1.2:8000/v1"
    calls = []
    def respond(request):
        assert str(request.url) == url + "/models"
        assert "authorization" not in request.headers
        calls.append(request)
        return response
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    for response, failure in [
        (httpx.Response(302, headers={"Location": "https://example.org"}), "local_response"),
        (httpx.Response(403), "local_auth"),
        (httpx.Response(200, content=b" " * 524289), "local_response"),
        (httpx.Response(200, json={"data": [{"id": "sk-secret"}, {"id": "../bad"}]}), "local_empty"),
    ]:
        with pytest.raises(ValueError, match=failure):
            asyncio.run(host.discover(providers, url, providers._NO_KEY))
    response = httpx.Response(200, json={"data": [{"id": name} for name in ("one", "one", "two:3", "org/a/b", "<bad>")]})
    assert asyncio.run(host.discover(providers, url, providers._NO_KEY)) == (["one", "org/a/b", "two:3"], False)
    assert len(calls) == 5


def test_mixed_local_catalog_pins_chat_routes_and_rechecks_on_save(tmp_path, monkeypatch):
    import httpx

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("{}")
    rows = [
        {"id": "chat", "capabilities": {"supported_inbound_formats": ["openai-chat-completions"]}},
        {"id": "multimodal", "capabilities": {"chat_completions": True, "image_generation": True}},
        {"id": "simple"},
        {"id": "decide", "capabilities": {"decisions": True, "vision": True}},
        {"id": "pictures", "capabilities": {"image_editing": True, "image_generation": True}},
        {"id": "other", "capabilities": {"supported_inbound_formats": ["openai-responses"]}},
        {"id": "not-chat", "capabilities": {"chat_completions": False}},
    ]
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": rows}))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    setup = host.Setup(providers, host.Catalog([]))
    address = "http://10.1.1.2:9000/v1"

    def send(op, **kw):
        return asyncio.run(setup.dispatch(dict(op=op, binding=BINDING, address=address, **kw)))

    expected = ["chat", "multimodal", "simple"]
    assert send("local_models")["models"] == expected
    assert send("local", model="pictures") == {"error": "local_changed"}
    saved = send("local", model="chat")
    name = providers.local_id(address)
    route = providers._read()["providers"][name]
    assert route["discover_models"] is False and sorted(route["models"]) == expected
    assert providers.status() == saved
    assert not providers._managed(name, {**route, "discover_models": True})
    assert not providers._managed(name, {**route, "key_env": "EXTERNAL"})
    rows[:] = [{"id": "new"}]
    assert send("local", model="chat", saved=saved["provider"]) == {"error": "local_changed"}
    assert providers.status() == saved
    assert send("local", model="new", saved=saved["provider"])["model"] == "new"
    assert "discover_models" not in providers._read()["providers"][name]
