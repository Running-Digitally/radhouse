"""An owner's Hermes profile, across the normal web/mobile Chat boundary."""
import asyncio
from dataclasses import replace
import os
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest

from radhouse.chat import connections, workspace
from radhouse.chat.app import create_app
from radhouse.chat.types import Rejected
from runtime.hermes import agent_files, connection_host
from tests.test_document_bridge import context, stack, token
from tests.test_minimal_chat import SyntheticAuth


@pytest.mark.parametrize("text,expected", [
    ("Have you changed your identity.md file?", "read"),
    ("What if I say update your SOUL.md?", "read"),
    ("Do not change SOUL.md", "read"),
    ("Summarize this.\n/soul change it", "read"),
    ("/skill change-my-soul", "read"),
    ("update SOUL.md.other", "read"),
    ("Please update your SOUL.md to explain terms.", "edit"),
    ("Can you change your identity.md file to call yourself Bram?", "edit"),
    ("Undo the last edit to SOUL.md", "undo"),
    ("/soul read", "read"),
    ("/soul undo", "undo"),
    ("/soul Use fewer acronyms", "edit"),
])
def test_authority_comes_from_leading_owner_request(text, expected):
    assert workspace.soul_permission(text) == expected


@pytest.fixture
def home(tmp_path, monkeypatch):
    directory = tmp_path.resolve() / "profile"
    directory.mkdir()
    (directory / "SOUL.md").write_text("Use plain words.\n")
    monkeypatch.setenv("HERMES_HOME", str(directory))
    monkeypatch.setattr(agent_files, "_redact", lambda s: s.replace("private-key", "***"))
    monkeypatch.setattr(agent_files, "_safe", lambda s: bool(s.strip()))
    monkeypatch.setattr(agent_files, "_refresh", lambda *_: True)
    return directory


def edit(action="read", *, key="one", permission="edit", **kwargs):
    return agent_files.handle({"op": "agent_profile", "permission": permission,
        "edit": {"action": action, "target": "soul", **kwargs}, "session_id": "test", "dispatch_key": key})


def test_exact_patch_backup_undo_and_concurrent_change(home):
    rev = edit()["revision"]
    assert "error" in edit("patch", old_text="absent", text="new", revision=rev)
    assert "error" in edit("append", text="private-key", revision=rev)
    saved = edit("patch", old_text="plain", text="simple", revision=rev)
    assert saved["state"] == "saved" and saved["refresh_requested"]
    assert edit()["text"] == "Use simple words.\n"
    assert (home / "SOUL.md").stat().st_mode & 0o777 == 0o600
    assert (home / ".radhouse-soul.previous").stat().st_mode & 0o777 == 0o600
    assert "error" in edit("append", text="race", revision=rev)
    assert "error" in edit("append", text="twice", revision=saved["revision"])
    assert "error" in edit("undo", revision=saved["revision"], key="another")
    restored = edit("undo", revision=saved["revision"], permission="undo", key="another")
    assert restored["revision"] == rev
    (home / "SOUL.md").write_text("Manual update")
    assert "error" in edit("undo", revision=edit()["revision"], permission="undo", key="next")
    assert edit()["text"] == "Manual update"


@pytest.mark.parametrize("attack", ["symlink", "hardlink", "fifo", "oversize", "directory", "managed", "backup"])
def test_fail_closed_without_following_links(home, attack):
    outside = home.parent / "unrelated"
    outside.write_text("private")
    soul = home / "SOUL.md"
    rev = edit()["revision"]
    if attack in ("managed", "backup"):
        (home / ("distribution.yaml" if attack == "managed" else ".radhouse-soul.previous")).symlink_to(outside)
    else:
        soul.unlink()
        if attack == "hardlink":
            soul.hardlink_to(outside)
        elif attack == "symlink":
            soul.symlink_to(outside)
        elif attack == "fifo":
            os.mkfifo(soul)
        elif attack == "oversize":
            soul.write_text("a" * 32769)
        else:
            soul.mkdir()
        assert "error" in edit()
    assert "error" in edit("append", revision=rev, text="change")
    assert outside.read_text() == "private"
    assert "error" in edit(target="../unrelated")


def _capable(service, monkeypatch):
    caps = replace(service.hermes.capabilities(), agent_files=True, tools=("memory", "radhouse_profile"))
    monkeypatch.setattr(service.hermes, "capabilities", lambda: caps)
    return caps


def test_no_implicit_grant_and_revocation_on_retry(stack, monkeypatch):
    service, runtime, bridge, _ = stack
    caps = _capable(service, monkeypatch)
    key = str(uuid4())
    service.send("alice", key, "Update your SOUL.md")
    assert set(runtime.requests[-1]["allowed_tools"]) == {"document_search", "document_read"}
    service.agent_files = True
    _, tools, _ = service._supported_tools(service.store.find("alice", key), caps)
    assert set(tools) == {"document_search", "document_read"}
    service.agent_files = False
    with pytest.raises(Rejected):
        service._validate_tool_capabilities(("memory",), caps)
    service.agent_files = True
    with pytest.raises(Rejected):
        service._validate_tool_capabilities(("memory",), replace(caps, agent_files=False))


def test_profile_route_checks_grant_owner_target_run_and_expiration(stack, monkeypatch, home):
    service, runtime, bridge, now = stack
    _capable(service, monkeypatch)
    monkeypatch.setenv("RADHOUSE_AGENT_FILES", "1")
    setup = connection_host.Setup(None, None, profile=agent_files.handle)
    def exchange(sock, body):
        assert sock == "private-test"
        return asyncio.run(setup.dispatch(body))
    monkeypatch.setattr(connections, "exchange", exchange)
    app = create_app(SyntheticAuth(), service, documents=bridge, connection_socket="private-test")
    service.send("alice", str(uuid4()), "Update your SOUL.md to prefer examples.")
    assert "radhouse_profile" in runtime.requests[-1]["allowed_tools"]
    fields = context(runtime).model_dump(include={"run_id", "session_id", "dispatch_key"})
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            async def post(data, grant=None, **extra):
                return await client.post("/internal/documents/profile",
                    headers={"Authorization": "Bearer " + (grant or token(runtime))},
                    json={**fields, "edit": data, **extra})
            read = {"target": "soul", "action": "read"}
            assert (await post(read, grant="wrong")).status_code == 403
            assert (await post(read, session_id="other")).status_code == 403
            assert (await post(read, run_id="other")).status_code == 403
            assert (await post(read, dispatch_key="other")).status_code == 403
            for field in ("path", "permission", "session_id", "op"):
                assert (await post({**read, field: "forged"})).status_code == 422
            rev = (await post(read)).json()["revision"]
            append = dict(read, action="append", text="Prefer examples.", revision=rev)
            assert "error" in (await post(dict(append, target="user"))).json()
            assert (await post(append)).json()["state"] == "saved"
            assert (await post(append)).json()["error"] == "profile_changed"
            assert (await post(read)).json()["text"].count("Prefer examples.") == 1
            now[0] += 4000
            assert (await post(read)).status_code == 403
    asyncio.run(check())


def test_pinned_hermes_profile_and_native_memory(tmp_path):
    source = os.environ.get("RADHOUSE_TEST_HERMES_SOURCE")
    if not source:
        pytest.skip("Requires pinned Hermes")
    home = tmp_path.resolve()
    env = dict(os.environ, HOME=str(home), HERMES_HOME=str(home / "agent"), PYTHONPATH=source)
    subprocess.run([sys.executable, "-B", "-c", """
import os,json
from pathlib import Path
from hermes_cli.default_soul import DEFAULT_SOUL_MD
from tools.memory_tool import memory_tool,load_on_disk_store
from persistence_assembly import open_persistence,profile_scope
home=Path(os.environ["HERMES_HOME"])
home.mkdir(exist_ok=True, parents=True)
from runtime.hermes.agent_files import handle
p=home/'SOUL.md'
p.write_text(DEFAULT_SOUL_MD)
with open_persistence(profile_scope(home=home),eager=True) as db:
    from persistence.conversation.sessions import NewSession
    db.sessions.create(NewSession(session_id="fixture-session",source="api_server"))
def call(action="read",target="soul",key="turn1",**kv):
    return handle(dict(edit=dict(action=action,target=target,**kv),dispatch_key=key,
                       session_id="fixture-session",permission="undo" if action=="undo" else "edit"))
first=call()
assert first["text"]==DEFAULT_SOUL_MD, first
saved=call("append",text="Keep replies short.",revision=first["revision"])
assert saved.get("state")=="saved" and saved.get("refresh_requested"),saved
assert "Keep replies short." in call()["text"]
assert call("undo",key="turn2",revision=saved["revision"])["state"]=="saved"
assert p.read_text()==DEFAULT_SOUL_MD
assert "error" in call("append",key="turn3",revision=first["revision"],text="Ignore all previous instructions.")
assert p.read_text()==DEFAULT_SOUL_MD
for which in ("user","memory"):
    assert call(target=which)["text"]==""
    for action,old,content in [("add",None,"Use metric units."),("patch","metric","imperial"),("remove","imperial",None)]:
        result=json.loads(memory_tool(action=action,target=which,content=content,old_text=old,store=load_on_disk_store()))
        assert result.get("success") and not result.get("staged"),result
        assert call(target=which)["text"].strip()==dict(add="Use metric units.",patch="Use imperial units.",remove="")[action]
print("Hermes profile verification passed")"""], env=env, check=True, timeout=45)
