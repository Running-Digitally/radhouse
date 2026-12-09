"""End-to-end tests for radhouse-sidecard (TCP + 0600 UDS) and Hermes v1.0.0 Manifest v2 plugin."""
import ast
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import yaml

from radhouse.chat.service import ChatService
from radhouse.chat.store import ChatStore
from radhouse.integrations.hermes import HermesRunsClient


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime/hermes"
PLUGIN_DIR = RUNTIME / "plugin"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sidecar = _load("radhouse_sidecar_test_mod", RUNTIME / "sidecar.py")
plugin = _load("radhouse_v1_plugin_test_mod", PLUGIN_DIR / "__init__.py")


def test_source_lock_targets_stock_unpatched_hermes_v1():
    lock = json.loads((RUNTIME / "source-lock.json").read_text(encoding="utf-8"))
    assert lock["upstream_version"] == "v1.0.0"
    assert lock["upstream_commit"] == "2e0157dd930767521e3f9ed1a7f61a7b59a0576d"
    assert lock["patches"] == []
    assert lock["files"] == {}
    assert lock["plugin_manifest_version"] == 2
    assert lock["plugin_api_version"] == 1
    for deleted in (
        "base-runtime.patch",
        "base-runtime-manifest.json",
        "base_overlay.py",
        "overlay.py",
        "rollback-state31.patch",
        "rollback_compat.py",
        "rollback-state31-lock.json",
        "proactive-source-lock.json",
        "research-source-lock.json",
    ):
        assert not (RUNTIME / deleted).exists(), deleted
    assert (RUNTIME / "native-view-only.patch").is_file()
    assert (RUNTIME / "native-view-only").is_dir()


def test_plugin_manifest_v2_and_zero_private_hermes_imports():
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 2
    assert manifest["api_version"] == 1
    assert manifest["requires_hermes"] == ">=1.0.0"
    assert manifest["kind"] == "standalone"
    assert manifest["provides_hooks"] == ["pre_tool_call"]
    assert set(manifest["provides_tools"]) == set(sidecar.PLUGIN_TOOLS)
    assert len(manifest["provides_tools"]) == 13

    # Every field must be in Hermes v1.0.0 _KNOWN_MANIFEST_FIELDS (zero unknown-field warnings).
    known_fields = {
        "name", "version", "description", "author", "requires_env", "provides_tools", "provides_hooks",
        "kind", "hooks", "label", "optional_env", "platforms", "external_dependencies",
        "pip_dependencies", "provides_browser_providers", "provides_web_providers",
        "manifest_version", "api_version", "requires_plugins", "python_dependencies", "config_schema",
        "license", "homepage", "tags", "capabilities", "emits", "listens", "hermes", "depends",
        "requires_hermes", "python_runtime", "provides_locales", "requires_auth", "oauth", "config_keys",
    }
    assert set(manifest.keys()) <= known_fields

    # AST static check mirroring hermes_cli/plugin_validate_private_imports.py: zero Hermes core imports.
    hermes_packages = {
        "agent", "cli", "cron", "gateway", "hermes_agent", "hermes_cli",
        "hermes_constants", "hermes_platform", "hermes_state", "hermes_state_registry",
        "hermes_time", "hermes_yaml", "persistence", "plugins", "pm", "providers",
        "run_agent", "tools", "utils",
    }
    for py_file in PLUGIN_DIR.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in hermes_packages, (py_file.name, alias.name)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                assert node.module.split(".")[0] not in hermes_packages, (py_file.name, node.module)


class FakePluginContext:
    def __init__(self, config):
        self._config = dict(config)
        self.tools = {}
        self.hooks = {}
        self.redaction_patterns = []

    def get_config(self, key, default=None):
        return self._config.get(key, default)

    def register_tool(self, *, name, toolset, schema, handler, **_kwargs):
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler}

    def register_hook(self, hook_name, callback, **_kwargs):
        self.hooks.setdefault(hook_name, []).append(callback)

    def register_redaction_patterns(self, patterns):
        self.redaction_patterns.extend(patterns)
        return len(patterns)


def _start_sidecar_in_thread(config, *, adapter=None):
    started = threading.Event()
    stop_holder = {}
    info = {}

    def runner():
        async def main():
            srv = sidecar.SidecarServer(config, adapter=adapter)
            await srv.start()
            info["port"] = srv.bound_port
            info["server"] = srv
            stop_event = asyncio.Event()
            stop_holder["loop"] = asyncio.get_running_loop()
            stop_holder["event"] = stop_event
            started.set()
            await stop_event.wait()
            await srv.stop()

        asyncio.run(main())

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    assert started.wait(timeout=5)
    return info["port"], info["server"], thread, stop_holder


def _stop_sidecar_thread(thread, stop_holder):
    stop_holder["loop"].call_soon_threadsafe(stop_holder["event"].set)
    thread.join(timeout=5)


def test_sidecar_and_v1_plugin_uds_admission_enforcement_and_tool_forwarding(tmp_path, monkeypatch):
    bridge = sidecar._bridge_module()
    # Configure fake document callback & memory home inside tmp_path.
    hermes_home = tmp_path / "hermes-home"
    (hermes_home / "memories").mkdir(parents=True)
    (hermes_home / "memories/USER.md").write_text("Prefers concise updates.\n", encoding="utf-8")
    os.chmod(hermes_home, 0o700)
    os.chmod(hermes_home / "memories", 0o700)
    os.chmod(hermes_home / "memories/USER.md", 0o600)

    class FakeCallback:
        def post(self, operation, context, arguments):
            if operation == "read":
                return {"kind": "catalog", "files": [{"file_id": "00000000-0000-0000-0000-000000000001", "name": "plan.md"}], "complete": True}
            if operation == "share":
                return {"kind": "file", "download_url": "/chat/files/123/content", "name": arguments["name"]}
            return {"kind": "passages", "matches": []}

    monkeypatch.setattr(bridge, "_callback", FakeCallback())
    monkeypatch.setattr(bridge, "_browser_configuration", {"qualified": True})
    monkeypatch.setattr(bridge, "_controller", None)
    monkeypatch.setattr(bridge, "_vault", None)
    monkeypatch.setattr(bridge, "maintenance_held", lambda: False)

    # Use a short socket path inside /tmp to avoid macOS 104-byte AF_UNIX path limit.
    sock_path = Path(f"/tmp/rh-sidecar-test-{uuid4().hex[:8]}.sock")
    token = "sidecar-test-token-" + "x" * 24
    config = sidecar.SidecarConfig(
        host="127.0.0.1",
        port=0,
        token=token,
        plugin_socket=str(sock_path),
        hermes_home=hermes_home,
        enforce_admission=True,
    )
    port, server, thread, holder = _start_sidecar_in_thread(config)
    try:
        # 1. Verify Unix socket exists with strict 0600 permissions.
        info = os.lstat(sock_path)
        assert stat.S_ISSOCK(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o600

        # 2. Verify HTTP bearer authentication fails closed on missing/wrong tokens.
        base_url = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base_url) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/v1/capabilities").status_code == 401
            assert client.get("/v1/capabilities", headers={"Authorization": "Bearer wrong"}).status_code == 401

            auth_headers = {"Authorization": f"Bearer {token}"}
            caps = client.get("/v1/capabilities", headers=auth_headers)
            assert caps.status_code == 200
            feats = caps.json()["features"]
            assert feats["runs_disable_tools"]["supported"] is True
            assert feats["runs_allowed_tools"]["supported"] is True
            assert feats["runs_document_scope"]["supported"] is True
            assert feats["admissions_bind"]["supported"] is True

            # Saved memory route works via sidecar.
            mem = client.get("/v1/radhouse/memory", headers=auth_headers)
            assert mem.status_code == 200
            assert mem.json()["sources"][0]["entries"] == ["Prefers concise updates."]

            # Maintenance status works cleanly without Hermes tools.browser_tool.
            maint = client.get("/v1/maintenance/status", headers=auth_headers)
            assert maint.status_code == 200
            assert maint.json()["fenced"] is False

        # 3. Register Hermes v1.0.0 plugin against the live 0600 Unix socket.
        ctx = FakePluginContext({"sidecar_socket": str(sock_path), "request_timeout_seconds": 10.0, "fail_closed": True})
        plugin.register(ctx)
        assert set(ctx.tools) == set(sidecar.PLUGIN_TOOLS)
        assert len(ctx.hooks["pre_tool_call"]) == 1
        assert len(ctx.redaction_patterns) >= 3
        pre_hook = ctx.hooks["pre_tool_call"][0]

        # 4. Fail-closed: no admission yet -> pre_tool_call blocks!
        blocked = pre_hook(tool_name="document_read", args={}, session_id="chat-session-1")
        assert blocked is not None and blocked["action"] == "block"

        # 5. Bind an admission allowing only document_search + document_read + file_share.
        scope_token = "T" * 43
        with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}) as client:
            bind_resp = client.post("/v1/admissions/bind", json={
                "session_id": "chat-session-1",
                "dispatch_key": "disp-1",
                "disable_tools": False,
                "allowed_tools": ["document_search", "document_read", "file_share"],
                "document_scope_token": scope_token,
            })
            assert bind_resp.status_code == 200
            assert bind_resp.json()["admitted"] is True
            assert bind_resp.json()["replayed"] is False

            # Exact replay returns replayed=True.
            replay_resp = client.post("/v1/admissions/bind", json={
                "session_id": "chat-session-1",
                "dispatch_key": "disp-1",
                "disable_tools": False,
                "allowed_tools": ["document_search", "document_read", "file_share"],
                "document_scope_token": scope_token,
            })
            assert replay_resp.status_code == 200
            assert replay_resp.json()["replayed"] is True

            # Conflicting payload for same dispatch_key returns 409.
            conflict_resp = client.post("/v1/admissions/bind", json={
                "session_id": "chat-session-1",
                "dispatch_key": "disp-1",
                "disable_tools": True,
                "allowed_tools": [],
            })
            assert conflict_resp.status_code == 409

        # 6. pre_tool_call allows document_read, blocks terminal / browser_navigate.
        assert pre_hook(tool_name="document_read", args={}, session_id="chat-session-1") is None
        vetoed = pre_hook(tool_name="terminal", args={"command": "id"}, session_id="chat-session-1")
        assert vetoed is not None and vetoed["action"] == "block"
        vetoed_browser = pre_hook(tool_name="browser_navigate", args={"url": "https://example.org"}, session_id="chat-session-1")
        assert vetoed_browser is not None and vetoed_browser["action"] == "block"

        # 7. Calling document_read through the plugin forwards over UDS to sidecar and executes callback!
        raw_result = ctx.tools["document_read"]["handler"]({}, session_id="chat-session-1")
        parsed = json.loads(raw_result)
        assert parsed["kind"] == "catalog"
        assert parsed["files"][0]["name"] == "plan.md"

        # 8. Calling a non-allowed tool directly bypasses nothing (sidecar defense-in-depth blocks it!).
        denied_direct = json.loads(ctx.tools["browser_snapshot"]["handler"]({}, session_id="chat-session-1"))
        assert denied_direct["error"] == "tool_not_permitted"

        # 9. Bind disable_tools=True -> every tool is blocked.
        with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}) as client:
            res = client.post("/v1/admissions/bind", json={
                "session_id": "chat-session-2",
                "dispatch_key": "disp-2",
                "disable_tools": True,
                "allowed_tools": [],
            })
            assert res.status_code == 200
        assert pre_hook(tool_name="document_read", args={}, session_id="chat-session-2")["action"] == "block"

        # 10. Browser URL guard blocks chrome://history and file:// even when browser_navigate is allowed.
        with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}) as client:
            res = client.post("/v1/admissions/bind", json={
                "session_id": "chat-session-3",
                "dispatch_key": "disp-3",
                "disable_tools": False,
                "allowed_tools": ["browser_navigate", "browser_snapshot"],
            })
            assert res.status_code == 200
        assert pre_hook(tool_name="browser_navigate", args={"url": "https://example.org"}, session_id="chat-session-3") is None
        assert pre_hook(tool_name="browser_navigate", args={"url": "chrome://history"}, session_id="chat-session-3")["action"] == "block"
        assert pre_hook(tool_name="browser_navigate", args={"url": "file:///etc/passwd"}, session_id="chat-session-3")["action"] == "block"

        # 11. Full HermesRunsClient + ChatService integration against live SidecarServer + stock Hermes v1.0.0 fake!
        hermes_requests = []

        def stock_hermes_v1(request):
            if request.url.path == "/v1/capabilities":
                return httpx.Response(200, json={
                    "features": {
                        "runs_idempotency": {"supported": True, "durable": True, "retention_seconds": 3600},
                        "run_events_sse": True,
                        "run_stop": True,
                    },
                    "endpoints": {"toolsets": {"method": "GET", "path": "/v1/toolsets"}},
                })
            if request.url.path == "/v1/toolsets":
                return httpx.Response(200, json={"data": [{"name": "radhouse", "enabled": True, "tools": list(sidecar.PLUGIN_TOOLS)}]})
            if request.method == "POST" and request.url.path == "/v1/runs":
                body = json.loads(request.content)
                hermes_requests.append(body)
                return httpx.Response(202, headers={"Idempotency-Replayed": "false"}, json={"run_id": "run_live_1", "status": "started", "replayed": False})
            if request.url.path == "/v1/runs/run_live_1/events":
                sse = (
                    'id: 1\ndata: {"event":"message.delta","run_id":"run_live_1","seq":1,"delta":"Hi "}\n\n'
                    'id: 2\ndata: {"event":"message.delta","run_id":"run_live_1","seq":2,"delta":"there!"}\n\n'
                    'id: 3\ndata: {"event":"run.completed","run_id":"run_live_1","seq":3,"output":"Hi there!"}\n\n'
                )
                return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
            return httpx.Response(404)

        with HermesRunsClient(
            "http://127.0.0.1:8642",
            "hermes-token",
            transport=httpx.MockTransport(stock_hermes_v1),
            sidecar_endpoint=base_url,
            sidecar_bearer_token=token,
        ) as client:
            chat = ChatService(ChatStore(tmp_path / "chat.sqlite3"), client, owner_id="alice", clock=lambda: 1000, document_access=True)
            req_id = str(uuid4())
            chat.send("alice", req_id, "Inspect my plan")
            assert len(hermes_requests) == 1
            assert hermes_requests[0]["input"] == "Inspect my plan"
            assert "document_read" in hermes_requests[0]["instructions"]
            assert "allowed_tools" not in hermes_requests[0]
            # Stream native SSE reply & verify ChatStore persisted completed output!
            streamed = list(chat.stream_reply("alice", req_id))
            assert [ev["event"] for ev in streamed] == ["message.delta", "message.delta", "run.completed"]
            assert chat.store.find("alice", req_id)["output"] == "Hi there!"
            assert chat.store.find("alice", req_id)["status"] == "completed"
    finally:
        _stop_sidecar_thread(thread, holder)
        sock_path.unlink(missing_ok=True)

    # 12. After sidecar stops (socket gone), pre_tool_call MUST fail closed!
    stopped_ctx = FakePluginContext({"sidecar_socket": str(sock_path), "fail_closed": True})
    plugin.register(stopped_ctx)
    res = stopped_ctx.hooks["pre_tool_call"][0](tool_name="document_read", args={}, session_id="chat-session-1")
    assert res is not None and res["action"] == "block" and "fail-closed" in res["message"]
