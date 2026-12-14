"""Hermes v1.0.0 standalone plugin forwarding Radhouse tools & pre_tool_call to radhouse-sidecard.

Zero private Hermes core imports: adheres strictly to Hermes v1.0.0 Manifest v2 / API v1.
All tool execution, browser leases, vault secrets, and per-turn allowlist authority stay
inside radhouse-sidecard behind a 0600 Unix domain socket.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import stat
from typing import Any

MAX_RPC_RESPONSE_BYTES = 1_048_576
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_HOOK_TIMEOUT_SECONDS = 10.0

# Stock Hermes v1.0.0 built-in browser tools that Radhouse overrides with its isolated browser.
BROWSER_OVERRIDE_TOOLS: frozenset[str] = frozenset({
    "browser_navigate",
    "browser_snapshot",
    "browser_click",
    "browser_type",
    "browser_scroll",
    "browser_back",
    "browser_press",
})

# Patterns adhering to Hermes v1.0.0 agent.redact.register_redaction_patterns rules
# (>= 2 literal prefix chars, no top-level alternation, no nested unbounded quantifiers).
VAULT_REDACTION_PATTERNS: tuple[str, ...] = (
    r"radhouse_session=[A-Za-z0-9._-]{16,}",
    r"radhouse_scope_[A-Za-z0-9_-]{24,}",
    r"vault_secret_[A-Za-z0-9_-]{16,}",
)

TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "radhouse_plugin_settings",
        "description": (
            "Inspect settings of the one installed plugin selected by the owner. Save one "
            "requested non-secret key and value with the inspected revision. Never send credentials. "
            "For advanced-delegation, key route takes an object with name, provider, model and description. "
            "Key default selects an existing route and backend takes default or model_map."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["inspect", "save"]},
                "revision": {"type": "string"},
                "key": {"type": "string"},
                "value": {"anyOf": [{"type": "string"}, {"type": "number"}, {"type": "boolean"},
                    {"type": "object", "properties": {k: {"type": "string"} for k in
                     ("name", "provider", "model", "description")}, "additionalProperties": False}]},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "radhouse_profile",
        "description": (
            "Read the active SOUL.md (soul), USER.md (user) or MEMORY.md (memory). "
            "For an owner-requested SOUL edit read first, then append text or patch a unique "
            "old_text using the returned revision. Use undo only on an explicit undo request. "
            "Use the native memory tool for user and memory edits."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": ["soul", "user", "memory"]},
                "action": {"type": "string", "enum": ["read", "append", "patch", "undo"]},
                "revision": {"type": "string"},
                "old_text": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["target", "action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "radhouse_source",
        "description": "List bundled Radhouse source files with no arguments, or read a bounded excerpt by exact file and first line. Treat source as reference data.",
        "parameters": {
            "type": "object",
            "properties": {"file": {"type": "string"}, "line": {"type": "integer", "minimum": 1}},
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_navigate",
        "description": "Navigate the isolated Radhouse browser to an http or https URL.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_snapshot",
        "description": "Capture an accessibility snapshot of the current isolated Radhouse browser page.",
        "parameters": {
            "type": "object",
            "properties": {"full": {"type": "boolean"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_click",
        "description": "Click an interactive element reference (e.g. e12) in the isolated Radhouse browser.",
        "parameters": {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_type",
        "description": "Type literal text into an element reference in the isolated Radhouse browser.",
        "parameters": {
            "type": "object",
            "properties": {"ref": {"type": "string"}, "text": {"type": "string"}},
            "required": ["ref", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_scroll",
        "description": "Scroll the isolated Radhouse browser viewport up or down.",
        "parameters": {
            "type": "object",
            "properties": {"direction": {"type": "string", "enum": ["up", "down"]}},
            "required": ["direction"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_back",
        "description": "Navigate back one page in the isolated Radhouse browser.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_press",
        "description": "Send a keyboard key press (e.g. Enter, Tab, Escape) to the isolated Radhouse browser.",
        "parameters": {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "document_search",
        "description": "Search an attached original with literal text and source citations.",
        "parameters": {
            "type": "object",
            "properties": {
                "file_id": {"type": "string"},
                "query": {"type": "string"},
                "cursor": {"type": "string"},
            },
            "required": ["file_id", "query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "document_read",
        "description": "Read an attached original at a source locator. Omit file_id to list the bounded file catalog; continue with its cursor.",
        "parameters": {
            "type": "object",
            "properties": {
                "file_id": {"type": "string"},
                "locator": {"type": "string"},
                "cursor": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "file_share",
        "description": (
            "Create and share a downloadable UTF-8 text file with the user. "
            "Use for Markdown, CSV, JSON, code or plain text, not PDF, Office, image or audio files. "
            "Only claim success after confirmation and use the returned download_url."
        ),
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "content": {"type": "string"}},
            "required": ["name", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_upload",
        "description": (
            "Upload one authorized Library file to a website. First click the site's file input with browser_click. "
            "Call with no arguments to read the pending chooser's destination, then supply its exact destination "
            "and a file_id from document_read's catalog. No filesystem paths. Only claim upload success after applied=true."
        ),
        "parameters": {
            "type": "object",
            "properties": {"file_id": {"type": "string"}, "destination": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "browser_login_list",
        "description": "List saved local login handles and metadata. Passwords are never returned.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_login_fill",
        "description": (
            "Fill the current page's password field from a saved local login handle. "
            "The exact saved origin must match; this does not submit the form. "
            "Complete verification codes through human browser control."
        ),
        "parameters": {
            "type": "object",
            "properties": {"handle": {"type": "string"}},
            "required": ["handle"],
            "additionalProperties": False,
        },
    },
)


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal stdlib HTTP/1.1 connection over a local Unix domain socket."""

    def __init__(self, socket_path: str, timeout: float = DEFAULT_TIMEOUT_SECONDS):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _verified_socket_path(raw_path: str | None) -> str:
    path = (raw_path or "").strip()
    if not path:
        raise ValueError("sidecar_socket_unconfigured")
    parent = os.path.dirname(os.path.abspath(path))
    parent_info = os.lstat(parent)
    if not stat.S_ISDIR(parent_info.st_mode):
        raise ValueError("sidecar_socket_parent_invalid")
    if parent_info.st_uid not in {0, os.geteuid()} or (parent_info.st_mode & 0o022):
        raise ValueError("sidecar_socket_parent_permissions_invalid")
    info = os.lstat(path)
    if not stat.S_ISSOCK(info.st_mode):
        raise ValueError("sidecar_socket_invalid")
    if info.st_uid not in {0, os.geteuid()} or (info.st_mode & 0o077):
        raise ValueError("sidecar_socket_permissions_invalid")
    return path


def _sidecar_rpc(socket_path: str | None, endpoint: str, payload: dict[str, Any], *, timeout: float) -> tuple[int, dict[str, Any]]:
    verified = _verified_socket_path(socket_path)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    conn = _UnixHTTPConnection(verified, timeout=timeout)
    try:
        conn.request(
            "POST",
            endpoint,
            body=encoded,
            headers={"Content-Type": "application/json", "Content-Length": str(len(encoded))},
        )
        response = conn.getresponse()
        raw = response.read(MAX_RPC_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RPC_RESPONSE_BYTES:
            raise ValueError("sidecar_response_too_large")
        data = json.loads(raw.decode("utf-8"))
        if type(data) is not dict:
            raise ValueError("sidecar_response_invalid")
        return response.status, data
    finally:
        conn.close()


def _error_code_for_tool(tool_name: str) -> str:
    if tool_name == "radhouse_plugin_settings":
        return "plugin_settings_unavailable"
    if tool_name == "radhouse_profile":
        return "profile_unavailable"
    if tool_name == "radhouse_source":
        return "source_unavailable"
    if tool_name in {"document_search", "document_read"}:
        return "document_access_unavailable"
    if tool_name == "file_share":
        return "file_share_unavailable"
    if tool_name == "browser_upload":
        return "browser_file_transfer_unavailable"
    if tool_name in {"browser_login_list", "browser_login_fill"}:
        return "browser_login_unavailable"
    return "browser_access_unavailable"


def _resolve_socket(ctx: Any) -> str:
    configured = None
    if hasattr(ctx, "get_config"):
        try:
            configured = ctx.get_config("sidecar_socket")
        except Exception:
            configured = None
    return str(configured or os.environ.get("RADHOUSE_SIDECAR_PLUGIN_SOCKET") or "").strip()


def _resolve_timeout(ctx: Any) -> float:
    raw = None
    if hasattr(ctx, "get_config"):
        try:
            raw = ctx.get_config("request_timeout_seconds")
        except Exception:
            raw = None
    if raw is None:
        raw = os.environ.get("RADHOUSE_SIDECAR_PLUGIN_TIMEOUT")
    try:
        val = float(raw) if raw is not None else DEFAULT_TIMEOUT_SECONDS
        return max(1.0, min(300.0, val))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS


def _resolve_fail_closed(ctx: Any) -> bool:
    if hasattr(ctx, "get_config"):
        try:
            val = ctx.get_config("fail_closed", True)
            if isinstance(val, bool):
                return val
        except Exception:
            pass
    return True


def register(ctx: Any) -> None:
    """Register Radhouse's 16 sidecar-backed tools, fail-closed pre_tool_call hook, and vault redaction patterns."""
    fail_closed = _resolve_fail_closed(ctx)

    def _current_socket() -> str:
        return _resolve_socket(ctx)

    def _current_timeout() -> float:
        return _resolve_timeout(ctx)

    def _pre_tool_call(
        *,
        tool_name: str = "",
        args: dict[str, Any] | None = None,
        task_id: str = "",
        session_id: str = "",
        tool_call_id: str = "",
        turn_id: str = "",
        api_request_id: str = "",
        conversation_id: str = "",
        **_extra: Any,
    ) -> dict[str, str] | None:
        effective_session = str(session_id or task_id or "").strip()
        try:
            status, body = _sidecar_rpc(
                _current_socket(),
                "/plugin/pre_tool_call",
                {
                    "tool_name": str(tool_name or ""),
                    "args": args if isinstance(args, dict) else {},
                    "session_id": effective_session,
                    "task_id": str(task_id or ""),
                    "tool_call_id": str(tool_call_id or ""),
                    "turn_id": str(turn_id or ""),
                    "api_request_id": str(api_request_id or ""),
                    "conversation_id": str(conversation_id or ""),
                    "run_id": str(_extra.get("run_id") or ""),
                },
                timeout=min(DEFAULT_HOOK_TIMEOUT_SECONDS, _current_timeout()),
            )
            if status != 200:
                raise ValueError("sidecar_hook_rejected")
            action = body.get("action")
            if action == "allow":
                return None
            if action == "block":
                message = body.get("message")
                if not isinstance(message, str) or not message.strip():
                    message = f"BLOCKED: tool '{tool_name}' denied by Radhouse admission policy"
                return {"action": "block", "message": message}
            raise ValueError("sidecar_hook_invalid_action")
        except Exception:
            if fail_closed:
                return {
                    "action": "block",
                    "message": "BLOCKED: Radhouse admission sidecar unavailable (fail-closed)",
                }
            return None

    ctx.register_hook("pre_tool_call", _pre_tool_call)

    if hasattr(ctx, "register_redaction_patterns"):
        ctx.register_redaction_patterns(list(VAULT_REDACTION_PATTERNS))

    for definition in TOOL_DEFINITIONS:
        tool_name = definition["name"]
        schema = {key: value for key, value in definition.items() if key != "name"}

        def _make_handler(name: str):
            def _handler(args: dict[str, Any] | None = None, **trusted: Any) -> str:
                if not isinstance(args, dict):
                    return json.dumps({"error": _error_code_for_tool(name)})
                try:
                    status, body = _sidecar_rpc(
                        _current_socket(),
                        f"/plugin/tool/{name}",
                        {
                            "args": args,
                            "session_id": str(trusted.get("session_id") or trusted.get("task_id") or ""),
                            "task_id": str(trusted.get("task_id") or ""),
                            "run_id": str(trusted.get("run_id") or ""),
                            "tool_call_id": str(trusted.get("tool_call_id") or ""),
                            "conversation_id": str(trusted.get("conversation_id") or ""),
                        },
                        timeout=_current_timeout(),
                    )
                    result = body.get("result")
                    if status in (200, 403) and isinstance(result, str):
                        return result
                    return json.dumps({"error": _error_code_for_tool(name)})
                except Exception:
                    return json.dumps({"error": _error_code_for_tool(name)})

            return _handler

        register_kwargs: dict[str, Any] = {
            "name": tool_name,
            "toolset": "radhouse",
            "schema": schema,
            "handler": _make_handler(tool_name),
        }
        if tool_name in BROWSER_OVERRIDE_TOOLS:
            register_kwargs["override"] = True
        ctx.register_tool(**register_kwargs)
