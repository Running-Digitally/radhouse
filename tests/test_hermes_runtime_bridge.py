"""Exercise the pinned native admission/worker functions, not a second fake runtime."""

import asyncio
from contextlib import nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import threading
from types import ModuleType, SimpleNamespace
from typing import Any, Callable, Dict, List, Optional
import uuid

import pytest

RUNTIME = Path(__file__).resolve().parents[1] / "runtime/hermes"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bridge = load("radhouse_hermes_bridge", RUNTIME / "bridge.py")


class Response:
    def __init__(self, value, status=200, headers=None):
        self.status, self.headers = status, headers or {}
        self.body = json.dumps(value).encode()

    @property
    def value(self):
        return json.loads(self.body)


@pytest.fixture(autouse=True)
def reset_bridge(monkeypatch):
    monkeypatch.setattr(bridge, "_callback", None)
    monkeypatch.setattr(bridge, "_browser_configuration", None)
    monkeypatch.setattr(bridge, "_maintenance_configuration", None)
    monkeypatch.setattr(
        bridge,
        "_network_policy",
        {
            "schema": "radhouse.browser-network-policy.v1",
            "verified": False,
            "source": None,
            "verified_at": None,
            "enforcement": "vm_firewall",
            "allowed": [],
            "denied": [],
        },
    )
    monkeypatch.setattr(bridge, "_relays", {})
    monkeypatch.setattr(bridge, "_controller", None)
    monkeypatch.setattr(bridge, "_vault", None)
    monkeypatch.setattr(bridge, "_owned_browsers", {})


class ReceiptStore:
    """Transport-independent receipt boundary; native handler computes the fingerprint."""
    durable = True

    def __init__(self):
        self.records = {}

    def lookup(self, scope, key, fingerprint, **kwargs):
        value = self.records.get((scope, key))
        return ("missing", None) if value is None else (
            "reused" if value[0] == fingerprint else "conflict", value[1])

    def reserve(self, scope, key, fingerprint, run_id, status, **kwargs):
        outcome, record = self.lookup(scope, key, fingerprint)
        if record is not None:
            return outcome, record
        record = {"run_id": run_id, "status": dict(status)}
        self.records[(scope, key)] = (fingerprint, record)
        return "created", record

    def update_status(self, run_id, status):
        pass


def request(body, key="dispatch1"):
    async def read():
        return dict(body)
    return SimpleNamespace(json=read, headers={"Idempotency-Key": key}, path="/v1/runs")


def test_document_schema_catalog_continuation_and_private_error_redaction(monkeypatch):
    calls = []
    class Callback:
        def post(self, operation, context, arguments):
            calls.append((operation, context, arguments))
            return {"kind": "catalog", "files": [], "next_cursor": None, "complete": True}
    monkeypatch.setattr(bridge, "_callback", Callback())
    token = bridge.bind_run_context("run1", "chat1", "dispatch1", "secret-private-token")
    try:
        assert json.loads(bridge.document_handler("read", {"cursor": "catalog-page2"}, task_id="chat1"))["kind"] == "catalog"
        assert calls[0][2] == {"cursor": "catalog-page2"}
        assert json.loads(bridge.document_handler("read", {}, task_id="other")) == {"error": "document_access_unavailable"}
        assert len(calls) == 1
        assert json.loads(bridge.document_handler("read", {"locator": "page1"})) == {"error": "document_access_unavailable"}
    finally:
        bridge.reset_run_context(token)
    monkeypatch.setenv("HERMES_SESSION_ID", "chat1")
    assert json.loads(bridge.document_handler("read", {})) == {"error": "document_access_unavailable"}


@pytest.mark.parametrize("enforcement", ["vm_firewall", "browser_namespace_public_proxy"])
def test_firewall_information_is_unverified_by_default_and_not_a_url_permission(enforcement):
    value = SimpleNamespace(_run_idempotency_store=ReceiptStore())
    assert bridge.features(value)["browser_network_policy"]["verified"] is False
    assert bridge.http_url("http://192.0.2.20:8443/status")
    assert not bridge.http_url('file:///etc/passwd')
    assert not bridge.http_url('https://user:password@example.com')
    policy = {"schema": "radhouse.browser-network-policy.v1", "verified": True, "source": "the deployment target firewall snapshot",
        "verified_at": "2026-10-07T12:00:00+00:00", "enforcement": enforcement, "allowed": ["Configured destinations"], "denied": []}
    bridge.configure_network_policy(policy)
    with pytest.raises(ValueError):
        bridge.configure_network_policy({**policy, "enforcement": "proxy_flags_only"})
    prompt = bridge.trusted_browser_instructions("base instructions", bridge.BROWSER_TOOLS)
    assert 'not permission' in prompt
    assert 'the deployment target firewall snapshot' in prompt
    assert bridge.trusted_browser_instructions("base instructions", bridge.DOCUMENT_TOOLS) == "base instructions"
    with pytest.raises(ValueError):
        bridge.configure_network_policy({**policy, "verified_at": None})
    with pytest.raises(ValueError):
        bridge.configure_network_policy({**policy, "allowed": ["LAN café"]})
    from datetime import datetime, timedelta, timezone
    prepared_argument_1 = {**policy, 'verified_at': (datetime.now(timezone.utc) + timedelta(minutes=6)).isoformat()}
    with pytest.raises(ValueError):
        bridge.configure_network_policy(prepared_argument_1)


def test_failed_plugin_setup_cannot_advertise_partial_document_configuration(monkeypatch):
    monkeypatch.setattr(bridge, "_register", lambda ctx: (setattr(bridge, "_callback", object()), (_ for _ in ()).throw(ValueError("private path"))))
    with pytest.raises(ValueError, match="radhouse_plugin_configuration_unverified"):
        bridge.register(object())
    assert bridge._callback is None
    assert bridge.features(SimpleNamespace(_run_idempotency_store=ReceiptStore()))["runs_document_scope"]["supported"] is False


def test_native_child_environment_cannot_inherit_credentials_or_browser_profile(monkeypatch):
    monkeypatch.setattr(bridge, "_browser_configuration", {"chromium_path": "/fixed/chrome", "agent_browser_path": "/fixed/browser", "empty_config_path": "/fixed/empty.json"})
    token = bridge.bind_run_context("run1", "chat1", "dispatch1", None)
    try:
        clean = bridge.browser_environment({"PATH": "/usr/bin", "HOME": "/srv/example-home", "OPENAI_API_KEY": "secret",
            "DOCUMENT_SCOPE_TOKEN": "private", "AGENT_BROWSER_ARGS": "--no-sandbox", "AGENT_BROWSER_PROFILE": "/private/profile"})
        assert set(clean) == {"PATH", "HOME", "AGENT_BROWSER_EXECUTABLE_PATH", "AGENT_BROWSER_ARGS"}
        assert 'secret' not in json.dumps(clean)
        assert '--no-sandbox' not in json.dumps(clean)
        assert bridge.browser_argv() == ["/fixed/browser", "--config", "/fixed/empty.json", "--executable-path", "/fixed/chrome"]
    finally:
        bridge.reset_run_context(token)


def test_browser_arguments_cannot_override_native_options_and_text_remains_literal(monkeypatch):
    tools = ModuleType("tools")
    tools.browser_tool = SimpleNamespace(_cloud=SimpleNamespace(_is_local_mode=lambda: True))
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setattr(bridge, "_browser_configuration", {})
    token = bridge.bind_run_context("run1", "chat1", "dispatch1", None)
    seen = []
    try:
        for args in ({"ref": "--profile", "text": "safe"}, {"ref": "@e1", "text": "safe", "cdp": "ws://private"}):
            result = bridge.checked_browser_call("browser_type", args, {"task_id": "chat1"}, lambda: seen.append(args))
            assert json.loads(result) == {"error": "browser_access_unavailable"}
        result = bridge.checked_browser_call("browser_type", {"ref": "@e1", "text": "--config"},
                                             {"task_id": "chat1"}, lambda: "literal-text")
        assert result == 'literal-text'
        assert seen == []
    finally:
        bridge.reset_run_context(token)


def test_stationary_native_relay_retains_frame_with_unknown_capture_time(monkeypatch):
    async def idle(self):
        await asyncio.Event().wait()
    monkeypatch.setattr(bridge.NativeRelay, "listen", idle)
    async def run():
        relay = bridge.NativeRelay("chat1", 8123, "generation1")
        relay.ingest({"type": "status", "connected": True, "screencasting": True})
        relay.ingest({"type": "tabs", "tabs": [{"active": True, "url": "https://example.com/page?secret=1"}]})
        relay.ingest({"type": "frame", "data": __import__("base64").b64encode(b"\xff\xd8\xffactual-frame").decode(), "metadata": {"timestamp": 0}})
        first = await relay.snapshot(True)
        relay.ingest({"type": "frame", "data": __import__("base64").b64encode(b"\xff\xd8\xffnewer-frame").decode()})
        assert relay.accepts_frame(first["frame_id"], first["received_at"] + 1)
        assert not relay.accepts_frame(first["frame_id"], first["received_at"] + 31)
        assert not relay.accepts_frame("foreign-frame", first["received_at"] + 1)
        second = await relay.snapshot(True)
        assert first["frame_id"] != second["frame_id"]
        assert second == await relay.snapshot(True)
        assert first['captured_at'] is None
        assert first['received_at'] > 0
        assert first["url"] == "https://example.com/page"
        relay.ingest({"type": "url", "url": "http://192.0.2.10/second?token=hidden"})
        assert relay.url == 'http://192.0.2.10/second'
        assert relay.frame is None
        assert not relay.accepts_frame(first["frame_id"], first["received_at"] + 1)
        relay.ingest({"type": "frame", "data": __import__("base64").b64encode(b"\xff\xd8\xffsecond-frame").decode()})
        assert (await relay.snapshot(True))["frame_id"] != first["frame_id"]
        relay.ingest({"type": "status", "connected": False})
        assert relay.frame is None
        relay.task.cancel()
        with suppress(asyncio.CancelledError): await relay.task
    asyncio.run(run())


def test_native_input_accepts_displayed_frame_but_fences_page_age_and_viewport(monkeypatch):
    from types import SimpleNamespace
    import base64
    async def idle(self):
        await asyncio.Event().wait()
    monkeypatch.setattr(bridge.NativeRelay, "listen", idle)
    calls = []
    ack = SimpleNamespace(execute=True, outcome="reserved", command_id="input1", sequence=1)
    controller = SimpleNamespace(reserve_input=lambda *_:ack,
        complete_input=lambda *_, outcome:SimpleNamespace(outcome=outcome, sequence=1))
    monkeypatch.setattr(bridge, "_controller", controller)
    monkeypatch.setattr(bridge, "_control_modules", lambda:(SimpleNamespace(ControlRejected=ValueError),
        SimpleNamespace(human_commands=lambda *_:None, NativeRejected=RuntimeError)))
    owned = SimpleNamespace(identity=SimpleNamespace(session_id="chat1", generation="generation1"),
        operation_lock=threading.Lock(), viewport={"width":100,"height":100},
        channel=SimpleNamespace(submit_input=lambda *args:calls.append(args)),
        handle=lambda _:SimpleNamespace(outcome="applied"))
    async def run():
        relay = bridge.NativeRelay("chat1", 8123, "generation1")
        monkeypatch.setattr(bridge, "_relays", {"chat1":relay})
        relay.ingest({"type":"frame", "data":base64.b64encode(b"\xff\xd8\xfffirst").decode()})
        first = relay.frame["frame_id"]
        relay.ingest({"type":"frame", "data":base64.b64encode(b"\xff\xd8\xffsecond").decode()})
        body = {"lease_id":"lease1", "revision":1,"sequence":1,"viewport":owned.viewport,
            "frame_id":first,"operation":"click","arguments":{"x":20,"y":20}}
        assert bridge._human_input(owned,None,body)["outcome"] == "applied"
        assert bridge._human_input(owned,None,{**body,"operation":"navigate","frame_id":"older-untracked",
            "arguments":{"url":"https://example.org"}})["outcome"] == "applied"
        assert bridge._human_input(owned,None,{**body,"frame_id":"foreign-frame"})["outcome"] == "rejected"
        assert bridge._human_input(owned,None,{**body,"viewport":{"width":101,"height":100}})["outcome"] == "rejected"
        assert len(calls) == 2
        relay.ingest({"type":"url","url":"https://example.org/new-page"})
        relay.ingest({"type":"frame", "data":base64.b64encode(b"\xff\xd8\xffnew-page").decode()})
        assert bridge._human_input(owned,None,body)["outcome"] == "rejected"
        relay.frame["received_at"] -= 31
        assert bridge._human_input(owned,None,{**body,"operation":"press","arguments":{"key":"Enter"}})["outcome"] == "rejected"
        relay.task.cancel()
        with suppress(asyncio.CancelledError):await relay.task
    asyncio.run(run())


def test_rootless_root_file_and_unconfigured_maintenance_in_container(tmp_path, monkeypatch):
    f = tmp_path / "manifest.json"
    f.write_text('{"ok":true}')
    f.chmod(0o644)
    assert json.loads(bridge._root_file(f, 4096)) == {"ok": True}
    f.chmod(0o664)
    with pytest.raises(ValueError, match="maintenance_hold_unverified"):
        bridge._root_file(f, 4096)

    monkeypatch.setattr(bridge, "HOLD_PATH", tmp_path / "missing-hold.json")
    monkeypatch.setattr(bridge, "POLICY_PATH", tmp_path / "missing-policy.json")
    monkeypatch.setattr(bridge, "_maintenance_configuration", None)
    assert bridge._hold() == (None, None)
    assert bridge.maintenance_held() is False

    hold_file = tmp_path / "hold.json"
    hold_file.write_text("{}")
    hold_file.chmod(0o600)
    monkeypatch.setattr(bridge, "HOLD_PATH", hold_file)
    assert bridge._hold() == (None, None)

    monkeypatch.setattr(bridge, "_maintenance_configuration", ("a" * 64, "b" * 64))
    with pytest.raises(ValueError, match="maintenance_hold_unverified"):
        bridge._hold()
    assert bridge.maintenance_held() is True


def test_grant_admission_requires_exact_frozen_bearer_and_both_tools(monkeypatch):
    monkeypatch.setattr(bridge, "_callback", object())
    body = {"session_id": "chat1", "allowed_tools": list(bridge.DOCUMENT_TOOLS), "document_scope_token": "a" * 43}
    assert bridge.validate_admission(body, "dispatch1", True) is None
    assert bridge.validate_admission({**body, "document_scope_token": "a" * 42}, "dispatch1", True) == "invalid_document_scope"
    assert bridge.validate_admission({**body, "allowed_tools": ["document_read"]}, "dispatch1", True) == "document_scope_unavailable"
    assert bridge.validate_admission({**body, "allowed_tools": [*bridge.DOCUMENT_TOOLS, "terminal"]}, "dispatch1", True) == "document_scope_unavailable"
    assert bridge.validate_admission(body, "", True) == "document_scope_unavailable"
    monkeypatch.setattr(bridge, "_browser_configuration", {})
    browser = {"session_id": "chat1", "allowed_tools": ["browser_navigate", "terminal"]}
    assert bridge.validate_admission(browser, "dispatch1", True) == "browser_scope_unavailable"


def test_malformed_or_drifted_persistent_hold_stops_new_admission(monkeypatch):
    monkeypatch.setattr(bridge, "_hold", lambda: (_ for _ in ()).throw(ValueError("changed-root-policy")))
    assert bridge.maintenance_held() is True
    monkeypatch.setattr(bridge, "_hold", lambda: ({"cycle_id": "c" * 32, "boot_id": "previous-boot"}, "digest"))
    assert bridge.maintenance_held() is True  # A restart/reboot never clears the file gate.
    monkeypatch.setattr(bridge, "_hold", lambda: (None, None))
    assert bridge.maintenance_held() is False


def test_maintenance_producer_timestamp_matches_strict_operator_iso_schema(monkeypatch):
    from datetime import datetime, timezone
    tools = ModuleType("tools")
    tools.browser_tool = SimpleNamespace(_cleanup_lock=threading.Lock(), _active_sessions={})
    monkeypatch.setitem(sys.modules, "tools", tools)
    terminal_count = [0]
    monkeypatch.setitem(sys.modules, "radhouse_owner_terminal", SimpleNamespace(owner_terminal_active_count=lambda: terminal_count[0]))
    monkeypatch.setattr(bridge, "_hold", lambda: ({"cycle_id": "a" * 32}, "hold-digest"))
    monkeypatch.setattr(bridge, "_maintenance_configuration", ("b" * 64, "c" * 64))
    value = SimpleNamespace(_pending_agent_requests=0, _inflight_agent_runs=0, _active_run_tasks={})
    response = bridge.maintenance_status(value)
    checked = datetime.fromisoformat(response["checked_at"])
    assert checked.tzinfo is not None
    assert abs((datetime.now(timezone.utc) - checked).total_seconds()) < 1
    assert response['active_runs'] == response['active_browsers'] == 0
    assert response['active_terminals'] == 0
    assert response['verified'] is True
    terminal_count[0] = 1
    active = bridge.maintenance_status(value)
    assert active['active_terminals'] == active['active_runs'] == 1
    assert active['active_agent_runs'] == 0 and active['verified'] is True
    terminal_count[0] = None
    assert bridge.maintenance_status(value)['verified'] is False


@pytest.fixture
def bootstrap_runtime_policy(tmp_path, monkeypatch):
    bootstrap = load("radhouse_browser_bootstrap_policy_test", RUNTIME / "bootstrap.py")
    pinned_commit = json.loads((RUNTIME / "source-lock.json").read_text())["upstream_commit"]
    hermes = Path("/opt/hermes") / pinned_commit
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    files = {}
    for index in range(64):
        name = f"runtime_{index}.py"
        source = runtime / name
        source.write_text(f"# qualified runtime file {index}\n")
        files[name] = bootstrap.sha(source)
    value = {
        "schema": "radhouse.builder-maintenance.v1", "machine_id": "a" * 32,
        "browser_root": str(bootstrap.ROOT), "browser_helper_identity": "radhousebot",
        "browser_helper_sha256": bootstrap.sha(bootstrap.__file__), "agent_browser_channel": "reviewed",
        "runtime_files_sha256": files, "runtime_sha256": hashlib.sha256(bootstrap.canonical(files)).hexdigest(),
        "hermes_root": str(hermes), "hermes_python": str(hermes / "venv/bin/python"),
    }
    read_text, source_sha = Path.read_text, bootstrap.sha
    monkeypatch.setattr(Path, "read_text", lambda path, *args, **kwargs:
        "a" * 32 if path == Path("/etc/machine-id") else read_text(path, *args, **kwargs))
    monkeypatch.setattr(bootstrap, "root_bytes", lambda path: bootstrap.canonical(value))
    monkeypatch.setattr(bootstrap, "sha", lambda path:
        source_sha(runtime / Path(path).relative_to(hermes)) if Path(path).is_relative_to(hermes) else source_sha(path))
    return bootstrap, value, runtime


@pytest.mark.parametrize("count", [1, 32, 35, 36, 64])
def test_bootstrap_policy_accepts_reviewed_runtime_map_capacity(bootstrap_runtime_policy, count):
    bootstrap, value, _ = bootstrap_runtime_policy
    files = dict(list(value["runtime_files_sha256"].items())[:count])
    value["runtime_files_sha256"] = files
    value["runtime_sha256"] = hashlib.sha256(bootstrap.canonical(files)).hexdigest()
    assert bootstrap.policy(bootstrap.POLICY) == value


@pytest.mark.parametrize("machine_id", [None, "", "invalid", "b" * 32])
def test_bootstrap_policy_refuses_missing_or_wrong_private_target(bootstrap_runtime_policy, machine_id):
    bootstrap, value, _ = bootstrap_runtime_policy
    value["machine_id"] = machine_id
    with pytest.raises(ValueError, match="maintenance_target_unverified"):
        bootstrap.policy(bootstrap.POLICY)


@pytest.mark.parametrize("invalid", ["empty", "over_capacity", "wrong_type", "absolute_path", "parent_path",
    "malformed_digest", "non_string_digest", "map_digest", "file_digest"])
def test_bootstrap_policy_rejects_unverified_runtime_maps(bootstrap_runtime_policy, invalid):
    bootstrap, value, runtime = bootstrap_runtime_policy
    files = value["runtime_files_sha256"]
    if invalid == "empty":
        files.clear()
    elif invalid == "over_capacity":
        files["runtime_64.py"] = "a" * 64
    elif invalid == "wrong_type":
        files = list(files.items())
    elif invalid in {"absolute_path", "parent_path"}:
        name = {"absolute_path": "/runtime.py", "parent_path": "../runtime.py"}[invalid]
        files[name] = files.pop("runtime_0.py")
    elif invalid == "malformed_digest":
        files["runtime_0.py"] = "invalid"
    elif invalid == "non_string_digest":
        files["runtime_0.py"] = None
    elif invalid == "file_digest":
        (runtime / "runtime_0.py").write_text("# changed after qualification\n")
    value["runtime_files_sha256"] = files
    value["runtime_sha256"] = hashlib.sha256(bootstrap.canonical(files)).hexdigest()
    if invalid == "map_digest":
        value["runtime_sha256"] = "a" * 64
    with pytest.raises(ValueError, match="maintenance_runtime_unverified"):
        bootstrap.policy(bootstrap.POLICY)


def test_bootstrap_promotes_only_real_isolation_proof_and_unwraps_cycle_receipt(tmp_path, monkeypatch):
    bootstrap = load("radhouse_browser_bootstrap_test", RUNTIME / "bootstrap.py")
    selected = {"release_id": "a" * 32, "manifest_path": "fixed", "manifest_sha256": "b" * 64}
    manifest = {"agent_browser_version": "0.38.2", "agent_browser_sha256": "c" * 64,
        "chromium_sha256": "d" * 64, "runtime_sha256": "e" * 64}
    record = {"candidate": {"state": "staged", "candidate": selected}, "qualification": {"state": "qualified",
        **manifest, "same_session_frame_progression": True, "sandbox_enabled": False, "origin_guard_verified": True,
        "view_only_input_ignored": True, "chrome_control_guard_verified": True, "candidate": selected}}
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: 0)
    monkeypatch.setattr(bootstrap, "candidate", lambda item, policy: (tmp_path, manifest))
    assert bootstrap.staged_candidate(record) == selected
    with pytest.raises(ValueError, match="browser_qualification_unverified"):
        bootstrap.promote(record, {"runtime_sha256": "e" * 64})
    record["qualification"]["sandbox_enabled"] = True
    record["qualification"]["origin_guard_verified"] = False
    with pytest.raises(ValueError, match="browser_qualification_unverified"):
        bootstrap.promote(record, {"runtime_sha256": "e" * 64})
    record["qualification"]["origin_guard_verified"] = True
    record["qualification"]["chrome_control_guard_verified"] = False
    with pytest.raises(ValueError, match="browser_qualification_unverified"):
        bootstrap.promote(record, {"runtime_sha256": "e" * 64})
    assert not (tmp_path / "qualification.json").exists()


def test_chrome_control_endpoint_is_only_resolved_from_owned_daemon_descendants(tmp_path, monkeypatch):
    import os
    bootstrap = load("radhouse_browser_bootstrap_endpoint_test", RUNTIME / "bootstrap.py")
    proc, profile = tmp_path / "proc", tmp_path / "owned-profile"
    profile.mkdir(mode=0o700)
    (profile / "DevToolsActivePort").write_text("34567\n/devtools/browser/12345678-abcd\n")
    monkeypatch.setattr(bootstrap, "_PROC_ROOT", proc)
    chrome = tmp_path / "pinned-chrome"
    chrome.touch()
    def process(pid, executable, children, arguments):
        root = proc / str(pid)
        (root / "task" / str(pid)).mkdir(parents=True)
        (root / "exe").symlink_to(executable)
        (root / "cmdline").write_bytes(b"\0".join(arguments) + b"\0")
        (root / "status").write_text(f"Uid:\t{os.geteuid()} {os.geteuid()} {os.geteuid()} {os.geteuid()}\n")
        (root / "task" / str(pid) / "children").write_text(children)
    process(10, tmp_path / "native", "", [b"native"])
    worker = proc / "10/task/12"
    worker.mkdir()
    (worker / "children").write_text("11")  # Tokio spawns Chrome from a worker thread.
    process(11, chrome, "13", [bytes(chrome), b"--user-data-dir=" + bytes(profile)])
    process(13, chrome, "", [bytes(chrome), b"--type=renderer"])
    for pid, namespace in ((10, "pid:[1]"), (11, "pid:[1]"), (13, "pid:[2]")):
        (proc / str(pid) / "ns").mkdir()
        (proc / str(pid) / "ns/pid").symlink_to(namespace)
    (proc / "13/status").write_text(f"Uid:\t{os.geteuid()}\nSeccomp:\t2\nNoNewPrivs:\t1\n")
    process(99, chrome, "", [bytes(chrome), b"--user-data-dir=" + bytes(profile)])
    assert bootstrap.owned_chrome_endpoint(10, chrome) == "http://127.0.0.1:34567/devtools/browser/12345678-abcd"
    monkeypatch.setattr(bootstrap.sys, "platform", "linux")
    assert bootstrap.sandbox_evidence(10, chrome) is True
    (worker / "children").write_text("")
    with pytest.raises(ValueError, match="browser_chrome_identity_unverified"):
        bootstrap.owned_chrome_endpoint(10, chrome)  # Same executable elsewhere is never discovered.
    assert bootstrap.sandbox_evidence(10, chrome) is False
    (worker / "children").write_text("11")
    profile.chmod(0o755)
    with pytest.raises(ValueError, match="browser_chrome_identity_unverified"):
        bootstrap.owned_chrome_endpoint(10, chrome)
    profile.chmod(0o700)
    endpoint = profile / "DevToolsActivePort"
    endpoint.unlink()
    endpoint.symlink_to(tmp_path / "unrelated-endpoint")
    with pytest.raises(OSError):
        bootstrap.owned_chrome_endpoint(10, chrome)


@pytest.mark.parametrize("layout", ["argv", "title"])
@pytest.mark.parametrize("condition", ["valid", "no_sandbox", "setuid", "seccomp_flag", "namespace_flag",
    "renderer_substring", "wrong_executable", "wrong_uid", "seccomp_disabled", "new_privileges", "same_namespace"])
def test_renderer_sandbox_evidence_handles_linux_process_titles(tmp_path, monkeypatch, layout, condition):
    import os
    bootstrap = load("radhouse_browser_bootstrap_renderer_title_test", RUNTIME / "bootstrap.py")
    proc, chrome = tmp_path / "proc", tmp_path / "pinned-chrome"
    daemon, renderer = proc / "10", proc / "11"
    for root, child, namespace in ((daemon, "11", "pid:[1]"), (renderer, "", "pid:[2]")):
        (root / "task" / root.name).mkdir(parents=True)
        (root / "task" / root.name / "children").write_text(child)
        (root / "ns").mkdir()
        (root / "ns/pid").symlink_to(namespace)
        (root / "status").write_text(f"Uid:\t{os.geteuid()}\nSeccomp:\t2\nNoNewPrivs:\t1\n")
    (daemon / "cmdline").write_bytes(b"native\0")
    (renderer / "exe").symlink_to(chrome if condition != "wrong_executable" else tmp_path / "unrelated-chrome")
    arguments = [bytes(chrome), b"--type=renderer"]
    forbidden = {"no_sandbox": b"--no-sandbox", "setuid": b"--disable-setuid-sandbox",
        "seccomp_flag": b"--disable-seccomp-filter-sandbox", "namespace_flag": b"--disable-namespace-sandbox"}
    if condition in forbidden:
        arguments.append(forbidden[condition])
    if condition == "renderer_substring":
        arguments[1] = b"--type=renderer-extra"
    (renderer / "cmdline").write_bytes((b"\0" if layout == "argv" else b" ").join(arguments) + b"\0\0")
    if condition == "wrong_uid":
        (renderer / "status").write_text(f"Uid:\t{os.geteuid() + 1}\nSeccomp:\t2\nNoNewPrivs:\t1\n")
    if condition == "seccomp_disabled":
        (renderer / "status").write_text(f"Uid:\t{os.geteuid()}\nSeccomp:\t0\nNoNewPrivs:\t1\n")
    if condition == "new_privileges":
        (renderer / "status").write_text(f"Uid:\t{os.geteuid()}\nSeccomp:\t2\nNoNewPrivs:\t0\n")
    if condition == "same_namespace":
        (renderer / "ns/pid").unlink()
        (renderer / "ns/pid").symlink_to("pid:[1]")
    monkeypatch.setattr(bootstrap, "_PROC_ROOT", proc)
    monkeypatch.setattr(bootstrap.sys, "platform", "linux")
    assert bootstrap.sandbox_evidence(10, chrome) is (condition == "valid")


def test_process_title_normalizer_preserves_spaces_in_normal_nul_arguments():
    bootstrap = load("radhouse_browser_bootstrap_normal_arguments_test", RUNTIME / "bootstrap.py")
    arguments = [b"/pinned/chrome", b"--user-agent=contains --type=renderer --no-sandbox", b"--type=renderer"]
    assert bootstrap.process_command_tokens(b"\0".join(arguments) + b"\0") == arguments
    assert b"--no-sandbox" not in bootstrap.process_command_tokens(b"\0".join(arguments) + b"\0")
    assert bootstrap.process_command_tokens(b"\0".join(arguments[:-1]) + b"\0") == arguments[:-1]


def test_owned_process_children_stops_at_thread_and_process_bounds(tmp_path):
    bootstrap = load("radhouse_browser_bootstrap_child_bounds_test", RUNTIME / "bootstrap.py")
    tasks = tmp_path / "task"
    tasks.mkdir()
    for number in range(1, 130):
        (tasks / str(number)).mkdir()
        (tasks / str(number) / "children").write_text("")
    with pytest.raises(ValueError, match="browser_process_identity_unverified"):
        bootstrap.owned_process_children(tmp_path)
    for number in (128, 129):
        (tasks / str(number) / "children").unlink()
        (tasks / str(number)).rmdir()
    (tasks / "1/children").write_text(" ".join(map(str, range(1, 66))))
    with pytest.raises(ValueError, match="browser_process_identity_unverified"):
        bootstrap.owned_process_children(tmp_path)


@pytest.mark.parametrize("contents", ["80\n/devtools/browser/12345678\n", "34567\n/devtools/page/12345678\n",
    "34567\n/devtools/browser/12345678\nextra\n", "34567\n/devtools/browser/" + "a" * 500])
def test_chrome_control_endpoint_rejects_malformed_native_endpoint(tmp_path, monkeypatch, contents):
    import os
    bootstrap = load("radhouse_browser_bootstrap_bad_endpoint_test", RUNTIME / "bootstrap.py")
    proc, profile = tmp_path / "proc", tmp_path / "owned-profile"
    profile.mkdir(mode=0o700)
    (profile / "DevToolsActivePort").write_text(contents)
    root = proc / "10"
    root.mkdir(parents=True)
    chrome = tmp_path / "pinned-chrome"
    (root / "exe").symlink_to(chrome)
    (root / "cmdline").write_bytes(bytes(chrome) + b"\0--user-data-dir=" + bytes(profile) + b"\0")
    (root / "status").write_text(f"Uid:\t{os.geteuid()}\n")
    monkeypatch.setattr(bootstrap, "_PROC_ROOT", proc)
    with pytest.raises(ValueError, match="browser_chrome_identity_unverified"):
        bootstrap.owned_chrome_endpoint(10, chrome)


def test_bootstrap_verify_runs_bot_canary_after_package_or_reboot_changes(monkeypatch):
    bootstrap = load("radhouse_browser_bootstrap_verify_test", RUNTIME / "bootstrap.py")
    selected = {"release_id": "a" * 32, "manifest_path": "fixed", "manifest_sha256": "b" * 64}
    calls = []
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: 0)
    monkeypatch.setattr(bootstrap, "current_receipt", lambda: selected)
    monkeypatch.setattr(bootstrap, "candidate", lambda item, policy: (Path("fixed"), {}))
    def execute(argv, payload):
        calls.append((argv, json.loads(payload)))
        return b'{"state":"qualified","sandbox_enabled":true}'
    monkeypatch.setattr(bootstrap, "qualification_output", execute)
    result = bootstrap.verify({}, {"runtime_sha256": "e" * 64, "hermes_python": "/pinned/venv/python"})
    assert result["state"] == "verified"
    assert calls[0][0][:4] == ["/usr/sbin/runuser", "-u", "radhousebot", "--"]
    assert 'maintenance-qualify' in calls[0][0]
    assert calls[0][1] == {'candidate': selected}


@pytest.mark.parametrize("entrypoint", ["qualify", "verify"])
def test_bot_qualification_restores_private_umask_after_pam_reset(tmp_path, monkeypatch, entrypoint):
    import os
    import stat
    import subprocess
    bootstrap = load("radhouse_browser_bootstrap_private_profile_test", RUNTIME / "bootstrap.py")
    bot_uid = os.geteuid()
    identity = {"uid": bot_uid if entrypoint == "qualify" else 0}
    selected = {"release_id": "a" * 32, "manifest_path": "fixed", "manifest_sha256": "b" * 64}
    profile = tmp_path / "native-profile"
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: identity["uid"])
    monkeypatch.setattr(bootstrap.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=bot_uid))
    monkeypatch.setattr(bootstrap, "current_receipt", lambda: selected)
    monkeypatch.setattr(bootstrap, "candidate", lambda item, policy: (tmp_path, {}))

    def private_canary(*args, **kwargs):
        # Native children create the Chrome profile using the inherited mask.
        subprocess.run([sys.executable, "-I", "-c",
            "from pathlib import Path; import sys; p=Path(sys.argv[1]); p.mkdir(); (p/'DevToolsActivePort').write_text('private')",
            str(profile)], check=True, timeout=10)
        assert stat.S_IMODE(profile.stat().st_mode) == 0o700
        assert stat.S_IMODE((profile / "DevToolsActivePort").stat().st_mode) == 0o600
        return {"sandbox_enabled": True}

    monkeypatch.setattr(bootstrap, "qualify_pair", private_canary)

    def nested_runuser(argv, payload):
        assert argv[:4] == ["/usr/sbin/runuser", "-u", "radhousebot", "--"]
        assert "maintenance-qualify" in argv
        identity["uid"] = bot_uid
        os.umask(0o022)  # PAM resets the parent mask in verify's nested bot launch.
        return bootstrap.canonical(bootstrap.qualify(json.loads(payload), policy))

    monkeypatch.setattr(bootstrap, "qualification_output", nested_runuser)
    policy = {"hermes_root": str(tmp_path), "runtime_sha256": "e" * 64, "hermes_python": sys.executable}
    previous = os.umask(0o022)
    try:
        result = getattr(bootstrap, entrypoint)({"candidate": selected}, policy)
        assert result["state"] == ("qualified" if entrypoint == "qualify" else "verified")
    finally:
        os.umask(previous)


def test_qualification_rejects_wrong_identity_before_changing_umask(tmp_path, monkeypatch):
    import os
    bootstrap = load("radhouse_browser_bootstrap_private_profile_guard_test", RUNTIME / "bootstrap.py")
    actual_uid = os.geteuid()
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: actual_uid)
    monkeypatch.setattr(bootstrap.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=actual_uid + 1))
    monkeypatch.setattr(bootstrap, "staged_candidate", lambda *args: pytest.fail("wrong identity reached candidate"))
    previous = os.umask(0o022)
    try:
        with pytest.raises(ValueError, match="maintenance_bot_required"):
            bootstrap.qualify({}, {})
        assert os.umask(0o022) == 0o022
        assert not list(tmp_path.iterdir())
    finally:
        os.umask(previous)


def test_qualification_observation_timeout_waits_for_child_finally(tmp_path):
    bootstrap = load("radhouse_browser_qualification_cleanup_test", RUNTIME / "bootstrap.py")
    marker = tmp_path / "finally-finished"
    script = ("import pathlib,time\ntry:\n time.sleep(0.06)\n"
              "finally:\n pathlib.Path(__import__('sys').argv[1]).write_text('cleaned')\n")
    with pytest.raises(ValueError, match="browser_qualification_observation_interrupted"):
        bootstrap.qualification_output([sys.executable, "-I", "-c", script, str(marker)], b"{}", timeout=0.001)
    assert marker.read_text() == "cleaned"


@pytest.mark.parametrize("wait_error", [OSError, KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_qualification_repeated_termination_is_deferred_until_native_exit(monkeypatch, wait_error):
    bootstrap = load("radhouse_browser_qualification_signal_test", RUNTIME / "bootstrap.py")
    handlers, originals, waits = {}, {}, []
    def install(sig, handler):
        before = handlers.get(sig, "original")
        if sig not in originals:
            originals[sig] = before
        handlers[sig] = handler
        return before
    class Canary:
        returncode = None
        pid = 123
        def wait(self, timeout):
            waits.append(timeout)
            for sig in (bootstrap.signal.SIGTERM, bootstrap.signal.SIGINT):
                handlers[sig](sig, None)
            raise bootstrap.subprocess.TimeoutExpired("fixed-canary", timeout)
        def poll(self):
            pytest.fail("fallback must not depend on Popen polling")
        def kill(self):
            pytest.fail("canary must not be killed")
        def terminate(self):
            pytest.fail("canary must not be terminated")
    child = Canary()
    def reap(pid, options):
        assert (pid, options) == (123, 0)
        waits.append("native-reap")
        for sig in (bootstrap.signal.SIGTERM, bootstrap.signal.SIGINT):
            handlers[sig](sig, None)
        if len(waits) < 3:
            raise wait_error("failed observation")
        return pid, 0
    monkeypatch.setattr(bootstrap.signal, "signal", install)
    monkeypatch.setattr(bootstrap.subprocess, "Popen", lambda *args, **kwargs: child)
    monkeypatch.setattr(bootstrap.os, "waitpid", reap)
    with pytest.raises(ValueError, match="browser_qualification_observation_interrupted"):
        bootstrap.qualification_output(["fixed-canary"], b"{}", timeout=0.01)
    assert child.returncode == 0
    assert len(waits) == 3
    assert handlers == originals


@pytest.mark.parametrize("wait_error", [RuntimeError, KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_qualification_failed_wait_still_reaps_real_child_cleanup(tmp_path, monkeypatch, wait_error):
    bootstrap = load("radhouse_browser_qualification_wait_failure_test", RUNTIME / "bootstrap.py")
    marker = tmp_path / "finally-finished"
    real_process = bootstrap.subprocess.Popen
    class BrokenObserver(real_process):
        def wait(self, timeout=None):
            raise wait_error("diagnostic wait failed")
        def poll(self):
            pytest.fail("fallback must not depend on Popen polling")
    monkeypatch.setattr(bootstrap.subprocess, "Popen", BrokenObserver)
    script = ("import pathlib,time\ntry:\n time.sleep(0.04)\n"
              "finally:\n pathlib.Path(__import__('sys').argv[1]).write_text('cleaned')\n")
    with pytest.raises(ValueError, match="browser_qualification_observation_interrupted"):
        bootstrap.qualification_output([sys.executable, "-I", "-c", script, str(marker)], b"{}")
    assert marker.read_text() == "cleaned"


@pytest.mark.parametrize("arrives_during", ["stdout_read", "handler_restore"])
def test_qualification_rejects_signals_after_native_exit(monkeypatch, arrives_during):
    import io
    bootstrap = load("radhouse_browser_qualification_late_signal_test", RUNTIME / "bootstrap.py")
    handlers = {}
    files = []
    class Output(io.BytesIO):
        def read(self, *args):
            if self is files[1] and arrives_during == "stdout_read":
                handlers[bootstrap.signal.SIGTERM](bootstrap.signal.SIGTERM, None)
            return super().read(*args)
    def temporary_file():
        stream = Output()
        files.append(stream)
        return stream
    def install(sig, handler):
        previous = handlers.get(sig, "original")
        if handler == "original" and sig == bootstrap.signal.SIGINT and arrives_during == "handler_restore":
            handlers[bootstrap.signal.SIGTERM](bootstrap.signal.SIGTERM, None)
        handlers[sig] = handler
        return previous
    def completed(argv, **kwargs):
        kwargs["stdout"].write(b'{"state":"qualified","sandbox_enabled":true}')
        return SimpleNamespace(returncode=0, wait=lambda **kwargs: None)
    monkeypatch.setattr(bootstrap.tempfile, "TemporaryFile", temporary_file)
    monkeypatch.setattr(bootstrap.signal, "signal", install)
    monkeypatch.setattr(bootstrap.subprocess, "Popen", completed)
    with pytest.raises(ValueError, match="browser_qualification_observation_interrupted"):
        bootstrap.qualification_output(["fixed-canary"], b"{}")
    assert set(handlers.values()) == {"original"}


@pytest.mark.parametrize("script", ["import sys;sys.stdout.buffer.write(b'x'*65537)", "raise SystemExit(1)"])
def test_qualification_output_rejects_failure_and_oversized_result(script):
    bootstrap = load("radhouse_browser_qualification_result_test", RUNTIME / "bootstrap.py")
    with pytest.raises(ValueError, match="browser_current_qualification_failed"):
        bootstrap.qualification_output([sys.executable, "-I", "-c", script], b"{}")


def test_browser_promotion_is_readable_under_private_operator_umask(tmp_path, monkeypatch):
    import os
    bootstrap = load("radhouse_browser_bootstrap_permissions_test", RUNTIME / "bootstrap.py")
    selected = {"release_id": "a" * 32}
    manifest = {"agent_browser_version": "0.38.2", "agent_browser_sha256": "b" * 64,
        "chromium_sha256": "c" * 64, "runtime_sha256": "d" * 64}
    proof = {**manifest, "state": "qualified", "candidate": selected,
        **{key: True for key in ("same_session_frame_progression", "sandbox_enabled", "origin_guard_verified",
            "view_only_input_ignored", "chrome_control_guard_verified")}}
    monkeypatch.setattr(bootstrap.os, "geteuid", lambda: 0)
    monkeypatch.setattr(bootstrap, "staged_candidate", lambda _: selected)
    monkeypatch.setattr(bootstrap, "candidate", lambda *_: (tmp_path, manifest))
    monkeypatch.setattr(bootstrap, "current_receipt", lambda: None)
    monkeypatch.setattr(bootstrap, "receipt", lambda _: selected)
    monkeypatch.setattr(bootstrap, "root_bytes", lambda path: path.read_bytes())
    selections = []
    monkeypatch.setattr(bootstrap, "switch", lambda path: selections.append(path))
    old = os.umask(0o077)
    try:
        bootstrap.promote({"qualification": proof}, manifest)
        for name in ("manifest.json", "qualification.json"):
            assert (tmp_path / name).stat().st_mode & 0o777 == 0o644
        qualification = (tmp_path / "qualification.json").read_bytes()
        assert hashlib.sha256(qualification).hexdigest() == manifest["sandbox_proof_sha256"]
        (tmp_path / "qualification.json").chmod(0o600)
        bootstrap.promote({"qualification": proof}, manifest)
        assert (tmp_path / "qualification.json").stat().st_mode & 0o777 == 0o644
        assert (tmp_path / "qualification.json").read_bytes() == qualification
        assert selections == [tmp_path, tmp_path]
    finally:
        os.umask(old)


def test_standalone_socket_tmpdir_uses_private_dir_and_honors_override(tmp_path, monkeypatch):
    import os
    import shutil
    import stat

    created = []
    monkeypatch.setattr(bridge, "_standalone_socket_dir", None)
    monkeypatch.delenv("RADHOUSE_BROWSER_SOCKET_TMPDIR", raising=False)
    try:
        first = bridge._standalone_socket_tmpdir()
        created.append(first)
        second = bridge._standalone_socket_tmpdir()
        assert first == second
        info = Path(first).lstat()
        assert stat.S_ISDIR(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o700
        assert info.st_uid == os.getuid()
        assert first != "/tmp"

        shutil.rmtree(first)
        recreated = bridge._standalone_socket_tmpdir()
        created.append(recreated)
        assert recreated != first
        assert stat.S_IMODE(Path(recreated).lstat().st_mode) == 0o700

        override = tmp_path / "custom-sockets"
        monkeypatch.setenv("RADHOUSE_BROWSER_SOCKET_TMPDIR", str(override))
        assert bridge._standalone_socket_tmpdir() == str(override)
    finally:
        for path in created:
            shutil.rmtree(path, ignore_errors=True)
