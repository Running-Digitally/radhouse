"""radhouse-sidecard: standalone authority & lease supervisor for stock Hermes v1.0.0.

Hosts all Radhouse-owned routes previously monkey-patched into Hermes api_server.py:
- HTTP listener (RADHOUSE_SIDECAR_HOST:RADHOUSE_SIDECAR_PORT, Bearer RADHOUSE_SIDECAR_TOKEN)
  for radhouse-web control plane, admission binding, browser sessions, vault logins,
  owner terminal, saved memory, inference options, and maintenance fencing.
- 0600 Unix domain socket (RADHOUSE_SIDECAR_PLUGIN_SOCKET) for the Hermes v1.0.0 plugin's
  13 forwarded tools and fail-closed pre_tool_call admission gate.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
import hashlib
import hmac
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import signal
import stat
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import web

logger = logging.getLogger("radhouse.sidecar")

PACKAGE = Path(__file__).resolve().parent
PLUGIN_TOOLS = (
    "browser_navigate",
    "browser_snapshot",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_back",
    "browser_press",
    "document_search",
    "document_read",
    "file_share",
    "browser_upload",
    "browser_login_list",
    "browser_login_fill",
)
_TOOL_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MAX_ADMISSIONS = 256
_MAX_BODY_BYTES = 1_048_576
_NO_STORE = {"Cache-Control": "no-store"}


def _load_module(module_name: str, filename: str):
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = PACKAGE / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _bridge_module():
    return _load_module("radhouse_hermes_bridge", "bridge.py")


def _about_you_module():
    return _load_module("radhouse_about_you", "about_you.py")


def _owner_terminal_module():
    return _load_module("radhouse_owner_terminal", "owner_terminal.py")


def _native_inference_module():
    return _load_module("radhouse_native_inference", "native_inference.py")


def _browser_files_module():
    return _load_module("radhouse_browser_file_bridge", "browser_files.py")


@dataclass(frozen=True)
class SidecarConfig:
    host: str = "127.0.0.1"
    port: int = 8643
    token: str = field(default="", repr=False)
    plugin_socket: str = ""
    hermes_endpoint: str | None = None
    hermes_token: str | None = field(default=None, repr=False)
    hermes_home: Path | None = None
    enforce_admission: bool = True
    admission_ttl_seconds: int = 3600
    sidecar_config_path: Path | None = None
    state_dir: Path | None = None

    @classmethod
    def from_env(cls) -> "SidecarConfig":
        host = os.environ.get("RADHOUSE_SIDECAR_HOST", "127.0.0.1").strip() or "127.0.0.1"
        raw_port = os.environ.get("RADHOUSE_SIDECAR_PORT", "8643").strip()
        port = int(raw_port)
        if not 1 <= port <= 65535:
            raise ValueError("invalid_sidecar_port")
        token = os.environ.get("RADHOUSE_SIDECAR_TOKEN", "").strip()
        plugin_socket = os.environ.get("RADHOUSE_SIDECAR_PLUGIN_SOCKET", "").strip()
        hermes_endpoint = (os.environ.get("RADHOUSE_HERMES_ENDPOINT") or "").strip() or None
        hermes_token = (os.environ.get("RADHOUSE_HERMES_TOKEN") or "").strip() or None
        raw_home = (os.environ.get("RADHOUSE_HERMES_HOME") or os.environ.get("HERMES_HOME") or "").strip()
        hermes_home = Path(raw_home) if raw_home else None
        raw_enforce = os.environ.get("RADHOUSE_SIDECAR_ENFORCE_ADMISSION", "true").strip().lower()
        enforce_admission = raw_enforce not in {"0", "false", "no", "off"}
        raw_ttl = os.environ.get("RADHOUSE_SIDECAR_ADMISSION_TTL", "3600").strip()
        admission_ttl = max(60, min(86400, int(raw_ttl)))
        raw_cfg = (os.environ.get("RADHOUSE_SIDECAR_CONFIG") or "").strip()
        cfg_path = Path(raw_cfg) if raw_cfg else None
        raw_state = (os.environ.get("RADHOUSE_SIDECAR_STATE_DIR") or "").strip()
        state_dir = Path(raw_state) if raw_state else None
        return cls(
            host=host,
            port=port,
            token=token,
            plugin_socket=plugin_socket,
            hermes_endpoint=hermes_endpoint,
            hermes_token=hermes_token,
            hermes_home=hermes_home,
            enforce_admission=enforce_admission,
            admission_ttl_seconds=admission_ttl,
            sidecar_config_path=cfg_path,
            state_dir=state_dir,
        )


@dataclass
class AdmissionRecord:
    admission_id: str
    session_id: str
    dispatch_key: str
    fingerprint: str
    disable_tools: bool
    allowed_tools: frozenset[str]
    document_scope_token: str | None = field(default=None, repr=False)
    browser_owner: dict[str, str] | None = field(default=None, repr=False)
    run_id: str | None = None
    browser_instructions: str | None = None
    created_at: float = 0.0
    expires_at: float = 0.0


def _admission_fingerprint(body: dict[str, Any]) -> str:
    stable = {
        "session_id": body.get("session_id"),
        "dispatch_key": body.get("dispatch_key"),
        "disable_tools": bool(body.get("disable_tools", False)),
        "allowed_tools": list(body.get("allowed_tools") or ()),
        "document_scope_token": body.get("document_scope_token"),
        "browser_owner": body.get("browser_owner"),
        "model": body.get("model"),
        "provider": body.get("provider"),
        "model_options": body.get("model_options"),
        "inference": body.get("inference"),
    }
    raw = json.dumps(stable, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class AdmissionRegistry:
    """Thread-safe active per-session admission state enforced by the Hermes v1.0.0 plugin."""

    def __init__(self, *, ttl_seconds: int = 3600, enforce_admission: bool = True, clock=time.time):
        self.ttl_seconds = ttl_seconds
        self.enforce_admission = enforce_admission
        self.clock = clock
        self._lock = threading.RLock()
        self._by_session: dict[str, AdmissionRecord] = {}
        self._by_dispatch: dict[tuple[str, str], AdmissionRecord] = {}
        self._by_run: dict[str, AdmissionRecord] = {}

    def _prune_locked(self, now: float) -> None:
        expired_dispatches = [
            key for key, record in self._by_dispatch.items() if record.expires_at <= now
        ]
        for key in expired_dispatches:
            record = self._by_dispatch.pop(key, None)
            if record is None:
                continue
            if self._by_session.get(record.session_id) is record:
                self._by_session.pop(record.session_id, None)
            if record.run_id and self._by_run.get(record.run_id) is record:
                self._by_run.pop(record.run_id, None)

    def lookup_dispatch(self, session_id: str, dispatch_key: str, fingerprint: str) -> tuple[str, AdmissionRecord | None]:
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            record = self._by_dispatch.get((session_id, dispatch_key))
            if record is None:
                return "missing", None
            if record.fingerprint != fingerprint:
                return "conflict", record
            return "reused", record

    def bind(
        self,
        *,
        admission_id: str,
        session_id: str,
        dispatch_key: str,
        fingerprint: str,
        disable_tools: bool,
        allowed_tools: tuple[str, ...] | list[str],
        document_scope_token: str | None = None,
        browser_owner: dict[str, str] | None = None,
        run_id: str | None = None,
        browser_instructions: str | None = None,
    ) -> AdmissionRecord:
        with self._lock:
            now = self.clock()
            self._prune_locked(now)
            if len(self._by_dispatch) >= _MAX_ADMISSIONS and (session_id, dispatch_key) not in self._by_dispatch:
                oldest_key = min(self._by_dispatch, key=lambda k: self._by_dispatch[k].created_at)
                oldest = self._by_dispatch.pop(oldest_key)
                if self._by_session.get(oldest.session_id) is oldest:
                    self._by_session.pop(oldest.session_id, None)
                if oldest.run_id and self._by_run.get(oldest.run_id) is oldest:
                    self._by_run.pop(oldest.run_id, None)
            record = AdmissionRecord(
                admission_id=admission_id,
                session_id=session_id,
                dispatch_key=dispatch_key,
                fingerprint=fingerprint,
                disable_tools=disable_tools,
                allowed_tools=frozenset(allowed_tools),
                document_scope_token=document_scope_token,
                browser_owner=dict(browser_owner) if isinstance(browser_owner, dict) else None,
                run_id=run_id,
                browser_instructions=browser_instructions,
                created_at=now,
                expires_at=now + self.ttl_seconds,
            )
            self._by_session[session_id] = record
            self._by_dispatch[(session_id, dispatch_key)] = record
            if run_id:
                self._by_run[run_id] = record
            return record

    def attach_run(self, session_id: str, dispatch_key: str, run_id: str) -> AdmissionRecord | None:
        with self._lock:
            self._prune_locked(self.clock())
            record = self._by_dispatch.get((session_id, dispatch_key))
            if record is None:
                return None
            record.run_id = run_id
            self._by_run[run_id] = record
            return record

    def release(self, session_id: str, dispatch_key: str | None = None) -> bool:
        with self._lock:
            self._prune_locked(self.clock())
            if dispatch_key is not None:
                record = self._by_dispatch.pop((session_id, dispatch_key), None)
                if record is None:
                    return False
                if self._by_session.get(session_id) is record:
                    self._by_session.pop(session_id, None)
                if record.run_id and self._by_run.get(record.run_id) is record:
                    self._by_run.pop(record.run_id, None)
                return True
            record = self._by_session.pop(session_id, None)
            if record is None:
                return False
            self._by_dispatch.pop((session_id, record.dispatch_key), None)
            if record.run_id and self._by_run.get(record.run_id) is record:
                self._by_run.pop(record.run_id, None)
            return True

    def active_for_session(self, session_id: str) -> AdmissionRecord | None:
        with self._lock:
            self._prune_locked(self.clock())
            return self._by_session.get(session_id)

    def active_for_run(self, run_id: str) -> AdmissionRecord | None:
        with self._lock:
            self._prune_locked(self.clock())
            return self._by_run.get(run_id)

    def active_count(self) -> int:
        with self._lock:
            self._prune_locked(self.clock())
            return len(self._by_session)

    def check_tool(
        self,
        *,
        session_id: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        maintenance_held_fn=None,
    ) -> tuple[bool, str | None, AdmissionRecord | None]:
        if maintenance_held_fn is not None and maintenance_held_fn():
            return False, "BLOCKED: runtime maintenance is in progress", None
        record = self.active_for_session(session_id) if session_id else None
        if record is None:
            if self.enforce_admission:
                return False, f"BLOCKED: no active Radhouse admission for session ({tool_name})", None
            return True, None, None
        if record.disable_tools:
            return False, f"BLOCKED: tools are disabled for this turn ({tool_name})", record
        if tool_name not in record.allowed_tools:
            return False, f"BLOCKED: tool '{tool_name}' is not in the admitted allowlist for this turn", record
        if tool_name == "browser_navigate" and isinstance(args, dict):
            url = args.get("url")
            if not _bridge_module().http_url(url):
                return False, "BLOCKED: browser_navigate only permits http and https URLs", record
        return True, None, record


class _DurableIdempotencyShim:
    durable = True

    def __init__(self, statuses: dict[str, dict[str, Any]]):
        self._statuses = statuses

    def status_for_run(self, _scope: str, run_id: str) -> dict[str, Any] | None:
        return self._statuses.get(run_id)


class SidecarAdapter:
    """Adapter object compatible with bridge/about_you/owner_terminal/native_inference handlers."""

    _sidecar_mode = True

    def __init__(self, config: SidecarConfig, *, registry: AdmissionRegistry | None = None, inference_catalog=None):
        self.config = config
        self.admissions = registry or AdmissionRegistry(
            ttl_seconds=config.admission_ttl_seconds,
            enforce_admission=config.enforce_admission,
        )
        self.hermes_home = config.hermes_home
        self._run_statuses: dict[str, dict[str, Any]] = {}
        self._run_idempotency_store = _DurableIdempotencyShim(self._run_statuses)
        self._pending_agent_requests = 0
        self._inflight_agent_runs = 0
        self._active_run_tasks: dict[str, Any] = {}
        if inference_catalog is not None:
            self._radhouse_inference_catalog = inference_catalog

    def _check_auth(self, request: web.Request) -> web.Response | None:
        expected = self.config.token
        if not expected:
            return web.json_response({"error": "sidecar_auth_unconfigured"}, status=401, headers=_NO_STORE)
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return web.json_response({"error": "authentication_required"}, status=401, headers=_NO_STORE)
        supplied = auth[7:].strip()
        if not supplied or not hmac.compare_digest(supplied, expected):
            return web.json_response({"error": "authentication_required"}, status=401, headers=_NO_STORE)
        return None

    def _run_idempotency_scope(self, _request: web.Request) -> str:
        return "sidecar"

    def _session_model_override_for(self, _session_id: str | None) -> dict[str, Any] | None:
        return None

    def _resolve_route(self, _model: str | None) -> dict[str, Any] | None:
        return None

    def fetch_hermes_model_options(self, *, refresh: bool = False) -> dict[str, Any]:
        """Fetch GET /api/model/options from stock Hermes v1.0.0 over HTTP."""
        endpoint = self.config.hermes_endpoint
        if not endpoint:
            raise ValueError("hermes_endpoint_unconfigured")
        import httpx

        headers = {"Accept": "application/json"}
        if self.config.hermes_token:
            headers["Authorization"] = f"Bearer {self.config.hermes_token}"
        url = endpoint.rstrip("/") + "/api/model/options" + ("?refresh=true" if refresh else "")
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("invalid_hermes_model_options")
        return payload

    def record_run_status(self, run_id: str, session_id: str, status: str, **extra: Any) -> None:
        self._run_statuses[run_id] = {"run_id": run_id, "session_id": session_id, "status": status, **extra}


def _configure_bridge_from_file(path: Path) -> None:
    bridge = _bridge_module()
    raw = bridge._root_file(path, 256 * 1024)
    cfg = json.loads(raw)
    if type(cfg) is not dict:
        raise ValueError("invalid_sidecar_config")
    if cfg.get("callback_base_url"):
        bridge.configure_documents(
            bridge.Callback(
                cfg["callback_base_url"],
                cfg["callback_ca_file"],
                cfg["callback_tls_server_name"],
            )
        )
    if cfg.get("maintenance_policy_sha256") is not None or cfg.get("runtime_sha256") is not None:
        bridge.configure_maintenance(cfg.get("maintenance_policy_sha256"), cfg.get("runtime_sha256"))
    if cfg.get("browser_manifest_path"):
        manifest = json.loads(bridge._root_file(Path(cfg["browser_manifest_path"]), 64 * 1024))
        bridge.configure_browser(
            {
                key: manifest[key]
                for key in (
                    "agent_browser_version",
                    "agent_browser_path",
                    "agent_browser_sha256",
                    "chromium_path",
                    "chromium_sha256",
                    "sandbox_proof_sha256",
                    "empty_config_path",
                    "qualification_path",
                    "runtime_sha256",
                )
            }
        )
    if cfg.get("browser_stream_manifest_path"):
        stream_manifest = cfg["browser_stream_manifest_path"]
        stream_config = json.loads(bridge._root_file(Path(stream_manifest), 2 * 1024 * 1024))
        module_path = Path(stream_config["root"]) / "adapter/platform.py"
        if hashlib.sha256(bridge._root_file(module_path, 128 * 1024)).hexdigest() != stream_config["files"]["adapter/platform.py"]:
            raise ValueError("stream_installation_unverified")
        spec = importlib.util.spec_from_file_location("radhouse_selkies_platform", module_path)
        streaming = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = streaming
        spec.loader.exec_module(streaming)
        bridge._streaming = streaming
        streaming.configure(bridge, stream_manifest)
    if cfg.get("browser_network_policy_path"):
        bridge.configure_network_policy(
            json.loads(bridge._root_file(Path(cfg["browser_network_policy_path"]), 16 * 1024))
        )
    if cfg.get("browser_control_store"):
        bridge.configure_control(
            cfg["browser_control_store"],
            profile_home=cfg.get("browser_vault_home"),
        )


def _validate_id_field(value: Any, *, max_len: int = 255) -> str | None:
    if type(value) is not str or not 1 <= len(value) <= max_len:
        return None
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in value):
        return None
    return value


def _validate_allowed_tools(value: Any) -> tuple[str, ...] | None:
    if value is None:
        return ()
    if type(value) is not list or len(value) > 32:
        return None
    if any(type(name) is not str or _TOOL_NAME_RE.fullmatch(name) is None for name in value):
        return None
    if len(set(value)) != len(value):
        return None
    return tuple(value)


async def _read_json(request: web.Request, *, limit: int = _MAX_BODY_BYTES) -> tuple[dict[str, Any] | None, web.Response | None]:
    if request.content_length and request.content_length > limit:
        return None, web.json_response({"error": "request_too_large"}, status=413, headers=_NO_STORE)
    raw = await request.read()
    if len(raw) > limit:
        return None, web.json_response({"error": "request_too_large"}, status=413, headers=_NO_STORE)
    try:
        body = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, web.json_response({"error": "invalid_json"}, status=400, headers=_NO_STORE)
    if type(body) is not dict:
        return None, web.json_response({"error": "invalid_json"}, status=400, headers=_NO_STORE)
    return body, None


ADAPTER_KEY = web.AppKey("adapter", SidecarAdapter)


def create_http_app(adapter: SidecarAdapter) -> web.Application:
    """Create the Bearer-authenticated HTTP control plane application for radhouse-web."""
    app = web.Application(client_max_size=_MAX_BODY_BYTES)
    app[ADAPTER_KEY] = adapter

    async def handle_health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "radhouse-sidecard"}, headers=_NO_STORE)

    async def handle_capabilities(request: web.Request) -> web.Response:
        error = adapter._check_auth(request)
        if error is not None:
            return error
        bridge = _bridge_module()
        terminal = _owner_terminal_module()
        feats = {
            **bridge.features(adapter),
            **terminal.owner_terminal_features(),
            "runs_disable_tools": {"supported": True, "version": 1, "enforcement": "pre_tool_call_hook"},
            "runs_allowed_tools": {
                "supported": True,
                "durable": True,
                "version": 1,
                "mode": "exact_subset_of_profile",
                "max_names": 32,
                "enforcement": "pre_tool_call_hook",
            },
            "runs_browser_reset": {"supported": bridge._controller is not None, "version": 1},
            "admissions_bind": {"supported": True, "version": 1},
        }
        return web.json_response(
            {
                "object": "radhouse.sidecar.capabilities",
                "service": "radhouse-sidecard",
                "version": 1,
                "features": feats,
            },
            headers=_NO_STORE,
        )

    async def handle_admissions_bind(request: web.Request) -> web.Response:
        error = adapter._check_auth(request)
        if error is not None:
            return error
        bridge = _bridge_module()
        if bridge.maintenance_held():
            return web.json_response(
                {"error": "runtime_maintenance", "admitted": False},
                status=503,
                headers={**_NO_STORE, "Retry-After": "5"},
            )
        body, err = await _read_json(request)
        if err is not None:
            return err
        session_id = _validate_id_field(body.get("session_id"), max_len=512)
        dispatch_key = _validate_id_field(body.get("dispatch_key"), max_len=255)
        disable_tools = body.get("disable_tools", False)
        allowed_tools = _validate_allowed_tools(body.get("allowed_tools"))
        if session_id is None or dispatch_key is None or type(disable_tools) is not bool or allowed_tools is None:
            return web.json_response({"error": "invalid_admission_request", "admitted": False}, status=400, headers=_NO_STORE)
        if disable_tools and allowed_tools:
            return web.json_response({"error": "invalid_admission_request", "admitted": False}, status=400, headers=_NO_STORE)

        # Normalize optional nested inference block into top-level validation keys.
        inference_block = body.get("inference")
        if inference_block is not None and type(inference_block) is not dict:
            return web.json_response({"error": "inference_selection_invalid", "admitted": False}, status=409, headers=_NO_STORE)
        validation_body = dict(body)
        if isinstance(inference_block, dict):
            for key in ("provider", "model", "model_options"):
                if key in inference_block and key not in validation_body:
                    validation_body[key] = inference_block[key]
            validation_body["radhouse_inference"] = True

        scope_error = bridge.validate_admission(validation_body, dispatch_key, True)
        if scope_error:
            return web.json_response({"error": scope_error, "admitted": False}, status=400, headers=_NO_STORE)

        fingerprint = _admission_fingerprint(validation_body)
        outcome, existing = adapter.admissions.lookup_dispatch(session_id, dispatch_key, fingerprint)
        if outcome == "conflict":
            return web.json_response({"error": "admission_conflict", "admitted": False}, status=409, headers=_NO_STORE)
        if outcome == "reused" and existing is not None:
            return web.json_response(
                {
                    "admitted": True,
                    "replayed": True,
                    "admission_id": existing.admission_id,
                    "session_id": existing.session_id,
                    "dispatch_key": existing.dispatch_key,
                    "disable_tools": existing.disable_tools,
                    "allowed_tools": sorted(existing.allowed_tools),
                    "browser_instructions": existing.browser_instructions,
                },
                headers=_NO_STORE,
            )

        if validation_body.get("radhouse_inference") is True:
            inference_mod = _native_inference_module()
            inf_error = await inference_mod.inference_admission_error(adapter, validation_body)
            if inf_error:
                return web.json_response({"error": inf_error, "admitted": False}, status=409, headers=_NO_STORE)

        admission_id = f"adm_{uuid4().hex}"
        run_id = body.get("run_id")
        if run_id is not None and _validate_id_field(run_id, max_len=255) is None:
            return web.json_response({"error": "invalid_admission_request", "admitted": False}, status=400, headers=_NO_STORE)
        effective_run_id = run_id or admission_id

        if validation_body.get("browser_context") is not None:
            bc_err = await bridge.validate_browser_context_async(
                adapter, validation_body, effective_run_id, dispatch_key, request, admit=True
            )
            if bc_err:
                return web.json_response({"error": "browser_context_rejected", "admitted": False}, status=409, headers=_NO_STORE)

        browser_instructions = bridge.trusted_browser_instructions(None, allowed_tools)
        record = adapter.admissions.bind(
            admission_id=admission_id,
            session_id=session_id,
            dispatch_key=dispatch_key,
            fingerprint=fingerprint,
            disable_tools=disable_tools,
            allowed_tools=allowed_tools,
            document_scope_token=validation_body.get("document_scope_token"),
            browser_owner=validation_body.get("browser_owner"),
            run_id=effective_run_id,
            browser_instructions=browser_instructions,
        )
        adapter.record_run_status(
            effective_run_id,
            session_id,
            "queued",
            dispatch_key=dispatch_key,
            allowed_tools=list(allowed_tools),
        )
        return web.json_response(
            {
                "admitted": True,
                "replayed": False,
                "admission_id": record.admission_id,
                "session_id": record.session_id,
                "dispatch_key": record.dispatch_key,
                "disable_tools": record.disable_tools,
                "allowed_tools": list(allowed_tools),
                "browser_instructions": record.browser_instructions,
            },
            headers=_NO_STORE,
        )

    async def handle_admissions_attach(request: web.Request) -> web.Response:
        error = adapter._check_auth(request)
        if error is not None:
            return error
        body, err = await _read_json(request)
        if err is not None:
            return err
        session_id = _validate_id_field(body.get("session_id"), max_len=512)
        dispatch_key = _validate_id_field(body.get("dispatch_key"), max_len=255)
        run_id = _validate_id_field(body.get("run_id"), max_len=255)
        if not (session_id and dispatch_key and run_id):
            return web.json_response({"error": "invalid_admission_request"}, status=400, headers=_NO_STORE)
        record = adapter.admissions.attach_run(session_id, dispatch_key, run_id)
        if record is None:
            return web.json_response({"error": "admission_not_found"}, status=404, headers=_NO_STORE)
        status = str(body.get("status") or "running")
        adapter.record_run_status(
            run_id,
            session_id,
            status,
            dispatch_key=dispatch_key,
            allowed_tools=sorted(record.allowed_tools),
        )
        return web.json_response({"attached": True, "run_id": run_id, "session_id": session_id}, headers=_NO_STORE)

    async def handle_admissions_release(request: web.Request) -> web.Response:
        error = adapter._check_auth(request)
        if error is not None:
            return error
        body, err = await _read_json(request)
        if err is not None:
            return err
        session_id = _validate_id_field(body.get("session_id"), max_len=512)
        dispatch_key = body.get("dispatch_key")
        if session_id is None or (dispatch_key is not None and _validate_id_field(dispatch_key, max_len=255) is None):
            return web.json_response({"error": "invalid_admission_request"}, status=400, headers=_NO_STORE)
        run_id = body.get("run_id")
        terminal_status = body.get("status")
        if run_id and terminal_status in {"completed", "failed", "cancelled", "interrupted"}:
            adapter.record_run_status(str(run_id), session_id, str(terminal_status))
        released = adapter.admissions.release(session_id, dispatch_key=dispatch_key)
        return web.json_response({"released": released, "session_id": session_id}, headers=_NO_STORE)

    async def handle_browser_session(request: web.Request) -> web.Response:
        operation = request.path.rstrip("/").rsplit("/", 1)[-1]
        return await _bridge_module().handle_browser_session(adapter, request, operation=operation, api_server=None)

    async def handle_browser_logins(request: web.Request) -> web.Response:
        operation = request.path.rstrip("/").rsplit("/", 1)[-1]
        return await _bridge_module().handle_browser_logins(adapter, request, operation=operation)

    async def handle_browser_stream(request: web.Request) -> web.StreamResponse:
        return await _bridge_module().handle_browser_stream(adapter, request)

    async def handle_run_browser(request: web.Request) -> web.Response:
        error = adapter._check_auth(request)
        if error is not None:
            return error
        bridge = _bridge_module()
        run_id = request.match_info["run_id"]
        frame = request.path.endswith("/browser-frame")
        status = adapter._run_statuses.get(run_id)
        if status is None:
            return web.json_response({"error": "run_not_found"}, status=404, headers=_NO_STORE)
        session_id = status.get("session_id")
        names = list(status.get("allowed_tools") or ())
        base = {"run_id": run_id, "session_id": session_id}
        if (bridge._browser_configuration is None or not session_id
                or not set(names).intersection(bridge.BROWSER_TOOLS)
                or status.get("status") not in bridge.BROWSER_VIEW_STATUSES):
            return web.json_response(
                {**base, "state": "unavailable", "generation": None, "url": None},
                status=409 if frame else 200,
                headers=_NO_STORE,
            )
        try:
            stream = bridge._session_stream(session_id)
            if stream is None:
                return web.json_response(
                    {**base, "state": "idle", "generation": None, "url": None},
                    status=409 if frame else 200,
                    headers=_NO_STORE,
                )
            port, generation = stream
            result = await bridge._native_frame(port, want_frame=frame, session_id=session_id, generation=generation)
            if frame:
                return web.json_response(
                    {**base, "generation": generation, **{k: result[k] for k in ("jpeg", "received_at", "captured_at", "frame_id")}},
                    headers=_NO_STORE,
                )
            return web.json_response(
                {**base, "state": "live", "generation": generation, "url": result["url"]},
                headers=_NO_STORE,
            )
        except Exception:
            return web.json_response(
                {**base, "state": "unavailable", "generation": None, "url": None},
                status=409 if frame else 200,
                headers=_NO_STORE,
            )

    async def handle_owner_terminal(request: web.Request) -> web.Response:
        return await _owner_terminal_module().handle_owner_terminal(
            adapter, request, operation=request.match_info["operation"]
        )

    async def handle_about_you(request: web.Request) -> web.Response:
        return await _about_you_module().handle_about_you(adapter, request)

    async def handle_inference(request: web.Request) -> web.Response:
        return await _native_inference_module().handle_inference(adapter, request)

    async def handle_maintenance(request: web.Request) -> web.Response:
        return await _bridge_module().handle_maintenance(adapter, request)

    app.router.add_get("/health", handle_health)
    app.router.add_get("/v1/capabilities", handle_capabilities)
    app.router.add_post("/v1/admissions/bind", handle_admissions_bind)
    app.router.add_post("/v1/admissions/attach", handle_admissions_attach)
    app.router.add_post("/v1/admissions/release", handle_admissions_release)
    app.router.add_get("/v1/browser-stream/{tail:.*}", handle_browser_stream)
    app.router.add_post("/v1/browser-sessions/open", handle_browser_session)
    for op in ("status", "frame", "files", "reset"):
        app.router.add_post(f"/v1/browser-sessions/{{session_id}}/{op}", handle_browser_session)
    for op in ("take", "heartbeat", "input", "pause", "close", "visibility"):
        app.router.add_post(f"/v1/browser-sessions/{{session_id}}/control/{op}", handle_browser_session)
    for op in ("list", "save", "remove", "fill"):
        app.router.add_post(f"/v1/browser-sessions/{{session_id}}/logins/{op}", handle_browser_logins)
    app.router.add_get("/v1/runs/{run_id}/browser", handle_run_browser)
    app.router.add_get("/v1/runs/{run_id}/browser-frame", handle_run_browser)
    app.router.add_post("/v1/owner-terminal/{operation}", handle_owner_terminal)
    app.router.add_get("/v1/radhouse/memory", handle_about_you)
    app.router.add_get("/v1/inference/options", handle_inference)
    app.router.add_get("/v1/maintenance/status", handle_maintenance)
    app.router.add_post("/v1/maintenance/fence", handle_maintenance)
    app.router.add_post("/v1/maintenance/release", handle_maintenance)
    return app


def _dispatch_plugin_tool(adapter: SidecarAdapter, tool_name: str, args: dict[str, Any], record: AdmissionRecord | None, meta: dict[str, Any]) -> str:
    bridge = _bridge_module()
    session_id = str(meta.get("session_id") or meta.get("task_id") or "")
    run_id = (record.run_id if record and record.run_id else None) or str(meta.get("run_id") or session_id or uuid4().hex)
    dispatch_key = record.dispatch_key if record else str(meta.get("dispatch_key") or run_id)
    scope_token = record.document_scope_token if record else None
    browser_owner = record.browser_owner if record else None
    trusted = {"session_id": session_id, "task_id": session_id}

    token = bridge.bind_run_context(run_id, session_id, dispatch_key, scope_token, browser_owner)
    try:
        if tool_name in bridge.DOCUMENT_TOOLS:
            op = tool_name.removeprefix("document_")
            return bridge.document_handler(op, args, **trusted)
        if tool_name == "file_share":
            return bridge.file_share_handler(args, **trusted)
        if tool_name == "browser_upload":
            return _browser_files_module().agent_upload(bridge, args, **trusted)
        if tool_name in bridge.LOGIN_TOOLS:
            return bridge.login_tool_handler(tool_name, args, **trusted)
        if tool_name in bridge.BROWSER_TOOLS:
            return bridge.execute_browser_tool(tool_name, args, **trusted)
        return json.dumps({"error": "unknown_radhouse_tool"})
    finally:
        bridge.reset_run_context(token)


def create_plugin_app(adapter: SidecarAdapter) -> web.Application:
    """Create the 0600 Unix-socket RPC application consumed by the Hermes v1.0.0 plugin."""
    app = web.Application(client_max_size=_MAX_BODY_BYTES)
    app[ADAPTER_KEY] = adapter

    async def handle_plugin_health(_request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "radhouse-sidecard-plugin"}, headers=_NO_STORE)

    async def handle_pre_tool_call(request: web.Request) -> web.Response:
        body, err = await _read_json(request)
        if err is not None:
            return web.json_response(
                {"action": "block", "message": "BLOCKED: malformed pre_tool_call request"},
                status=200,
                headers=_NO_STORE,
            )
        tool_name = str(body.get("tool_name") or "").strip()
        session_id = str(body.get("session_id") or body.get("task_id") or "").strip()
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        if not tool_name:
            return web.json_response(
                {"action": "block", "message": "BLOCKED: missing tool_name"},
                status=200,
                headers=_NO_STORE,
            )
        bridge = _bridge_module()
        allowed, message, _ = adapter.admissions.check_tool(
            session_id=session_id,
            tool_name=tool_name,
            args=args,
            maintenance_held_fn=bridge.maintenance_held,
        )
        if not allowed:
            return web.json_response({"action": "block", "message": message}, status=200, headers=_NO_STORE)
        return web.json_response({"action": "allow"}, status=200, headers=_NO_STORE)

    async def handle_plugin_tool(request: web.Request) -> web.Response:
        tool_name = request.match_info["tool_name"]
        if tool_name not in PLUGIN_TOOLS:
            return web.json_response({"error": "unknown_radhouse_tool"}, status=404, headers=_NO_STORE)
        body, err = await _read_json(request)
        if err is not None:
            return err
        args = body.get("args")
        if not isinstance(args, dict):
            return web.json_response({"result": json.dumps({"error": "invalid_tool_arguments"})}, headers=_NO_STORE)
        session_id = str(body.get("session_id") or body.get("task_id") or "").strip()
        bridge = _bridge_module()
        allowed, message, record = adapter.admissions.check_tool(
            session_id=session_id,
            tool_name=tool_name,
            args=args,
            maintenance_held_fn=bridge.maintenance_held,
        )
        if not allowed:
            return web.json_response(
                {"result": json.dumps({"error": "tool_not_permitted", "message": message})},
                status=403,
                headers=_NO_STORE,
            )
        result_text = await asyncio.to_thread(_dispatch_plugin_tool, adapter, tool_name, args, record, body)
        redacted = bridge._redacted(result_text)
        return web.json_response({"result": redacted}, headers=_NO_STORE)

    app.router.add_get("/plugin/health", handle_plugin_health)
    app.router.add_post("/plugin/pre_tool_call", handle_pre_tool_call)
    app.router.add_post("/plugin/tool/{tool_name}", handle_plugin_tool)
    return app


def _prepare_plugin_socket_path(socket_path: Path) -> None:
    socket_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = socket_path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISSOCK(info.st_mode):
        socket_path.unlink()
    else:
        raise ValueError("plugin_socket_path_not_a_socket")


class SidecarServer:
    """Async lifecycle supervisor managing TCP HTTP + 0600 Unix plugin socket listeners."""

    def __init__(self, config: SidecarConfig, *, adapter: SidecarAdapter | None = None):
        self.config = config
        self.adapter = adapter or SidecarAdapter(config)
        self._http_runner: web.AppRunner | None = None
        self._plugin_runner: web.AppRunner | None = None
        self._http_site: web.TCPSite | None = None
        self._plugin_site: web.UnixSite | None = None
        self.bound_port: int | None = None

    async def start(self) -> None:
        if self.config.sidecar_config_path is not None:
            _configure_bridge_from_file(self.config.sidecar_config_path)
        elif self.config.state_dir is not None:
            state_dir = self.config.state_dir
            state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            bridge = _bridge_module()
            if bridge._controller is None:
                bridge.configure_control(str(state_dir / "browser-control.sqlite3"), profile_home=str(state_dir))

        http_app = create_http_app(self.adapter)
        self._http_runner = web.AppRunner(http_app, access_log=None)
        await self._http_runner.setup()
        self._http_site = web.TCPSite(self._http_runner, host=self.config.host, port=self.config.port)
        await self._http_site.start()
        sockets = self._http_site._server.sockets if self._http_site._server else []
        if sockets:
            self.bound_port = sockets[0].getsockname()[1]

        if self.config.plugin_socket:
            sock_path = Path(self.config.plugin_socket)
            _prepare_plugin_socket_path(sock_path)
            plugin_app = create_plugin_app(self.adapter)
            self._plugin_runner = web.AppRunner(plugin_app, access_log=None)
            await self._plugin_runner.setup()
            self._plugin_site = web.UnixSite(self._plugin_runner, path=str(sock_path))
            await self._plugin_site.start()
            os.chmod(sock_path, 0o600)

    async def stop(self) -> None:
        try:
            await _owner_terminal_module().shutdown_owner_terminals()
        except Exception:
            logger.debug("Owner terminal shutdown failed", exc_info=True)
        if self._plugin_runner is not None:
            await self._plugin_runner.cleanup()
            self._plugin_runner = None
        if self.config.plugin_socket:
            sock_path = Path(self.config.plugin_socket)
            try:
                if stat.S_ISSOCK(sock_path.lstat().st_mode):
                    sock_path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
        if self._http_runner is not None:
            await self._http_runner.cleanup()
            self._http_runner = None

    async def __aenter__(self) -> "SidecarServer":
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()


async def _serve_forever(config: SidecarConfig) -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass
    async with SidecarServer(config) as server:
        logger.info(
            "radhouse-sidecard listening on http://%s:%s (plugin_socket=%s)",
            config.host,
            server.bound_port or config.port,
            config.plugin_socket or "disabled",
        )
        await stop_event.wait()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run radhouse-sidecard for stock Hermes v1.0.0.")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--plugin-socket", default=None)
    args = parser.parse_args(argv)
    base = SidecarConfig.from_env()
    config = SidecarConfig(
        host=args.host or base.host,
        port=args.port if args.port is not None else base.port,
        token=base.token,
        plugin_socket=args.plugin_socket if args.plugin_socket is not None else base.plugin_socket,
        hermes_endpoint=base.hermes_endpoint,
        hermes_token=base.hermes_token,
        hermes_home=base.hermes_home,
        enforce_admission=base.enforce_admission,
        admission_ttl_seconds=base.admission_ttl_seconds,
        sidecar_config_path=base.sidecar_config_path,
        state_dir=base.state_dir,
    )
    if not config.token:
        print("RADHOUSE_SIDECAR_TOKEN is required", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(_serve_forever(config))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
