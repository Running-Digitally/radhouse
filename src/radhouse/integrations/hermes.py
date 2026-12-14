"""Bounded client for stock unpatched Hermes v1.0.0 HTTP Runs API + radhouse-sidecard.

Radhouse owns durable turn/dispatch records and delegates non-Hermes authority
(per-turn tool admission, isolated browser leases, local vault, saved memory,
owner terminal, and maintenance fencing) to radhouse-sidecard while speaking
100% standard Hermes v1.0.0 HTTP & SSE routes to Hermes itself.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import ipaddress
import json
import math
import os
import re
import time
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from radhouse.chat.types import InputFile, Rejected


MAX_INPUT_BYTES = 262_144
MAX_RESPONSE_BYTES = 1_048_576
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,128}")
HermesState = Literal[
    "queued", "running", "waiting_for_approval", "stopping",
    "completed", "failed", "cancelled", "interrupted",
]
_STATES = frozenset({
    "queued", "running", "waiting_for_approval", "stopping",
    "completed", "failed", "cancelled", "interrupted",
})
_TERMINAL_STATES = frozenset({"completed", "failed", "cancelled", "interrupted"})
_TERMINAL_EVENTS = frozenset({"run.completed", "run.failed", "run.cancelled", "run.interrupted"})
_ACTIVITY_LABELS = {
    "tool.started": "Using an assigned tool",
    "tool.completed": "Completed a tool step and preparing the next step",
    "reasoning.available": "Developing the next step",
    "subagent.start": "Delegating a bounded subtask",
    "subagent.complete": "Reviewing a delegated result",
    "run.steered": "Applying your guidance",
    "approval.responded": "Continuing after your decision",
    "run.stopping": "Stopping the active work",
}


class HermesGatewayError(RuntimeError):
    """A sanitized failure code; vendor bodies and credentials are discarded."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class HermesBrowserAdmissionRejected(HermesGatewayError):
    """Positive, fixed proof that an expired browser handoff created no run."""


class HermesInferenceAdmissionRejected(HermesGatewayError):
    """A fixed catalog rejection with positive proof that no run was admitted."""


@dataclass(frozen=True)
class RuntimeActivity:
    run_id: str
    event: str
    label: str
    updated_at: int


@dataclass(frozen=True)
class HermesDispatch:
    run_id: str
    session_id: str
    status: HermesState
    replayed: bool


@dataclass(frozen=True)
class HermesRun:
    run_id: str
    status: HermesState
    output: str | None = None
    permission_request: dict | None = None
    activity: RuntimeActivity | None = None
    session_id: str | None = None
    dispatch_key: str | None = None
    allowed_tools: tuple[str, ...] | None = None
    observation_sequence: int | None = None
    conversation_id: str | None = None


@dataclass(frozen=True)
class HermesRunEvent:
    event: str
    run_id: str
    seq: int | None = None
    delta: str | None = None
    text: str | None = None
    output: str | None = None
    status: HermesState | None = None
    error: str | None = None
    timestamp: float | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HermesCapabilities:
    idempotency_retention_seconds: int
    disable_tools: bool = False
    allowed_tools: bool = False
    guidance_receipts: bool = False
    document_scope: bool = False
    browser_view: bool = False
    browser_network_policy: dict | None = None
    file_share: bool = False
    browser_files: bool = False
    browser_control: bool = False
    browser_streaming: bool = False
    browser_credential_vault: bool = False
    run_events_sse: bool = False
    run_stop: bool = False
    model_options: bool = False
    session_model_lock: bool = False
    browser_reset: bool = False
    admissions_bind: bool = False
    source_guide: bool = False
    agent_files: bool = False
    sidecar_connected: bool = False
    toolsets: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()


def _validate_endpoint(endpoint: str, *, allow_private_http: bool = False, error_code: str = "invalid_hermes_endpoint") -> str:
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError(error_code)
    if parsed.scheme == "http":
        is_loopback = False
        try:
            is_loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            if not allow_private_http or "." in parsed.hostname:
                raise ValueError(error_code)
    return endpoint.rstrip("/") + "/"


def _validate_bearer(bearer_token: str, *, error_code: str = "invalid_hermes_bearer") -> str:
    if (
        not isinstance(bearer_token, str)
        or not bearer_token
        or len(bearer_token) > 4096
        or any(ord(character) <= 0x20 or ord(character) > 0x7E for character in bearer_token)
    ):
        raise ValueError(error_code)
    return bearer_token


class HermesRunsClient:
    """Synchronous transport for stock Hermes v1.0.0 gateway + optional radhouse-sidecard."""

    def __init__(
        self,
        endpoint: str,
        bearer_token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        connect_timeout: float = 5.0,
        read_timeout: float = 30.0,
        request_deadline: float = 40.0,
        sidecar_endpoint: str | None = None,
        sidecar_bearer_token: str | None = None,
        sidecar_bearer: str | None = None,
        sidecar_transport: httpx.BaseTransport | None = None,
        allow_private_http: bool | None = None,
    ):
        internal_http = (
            os.environ.get("RADHOUSE_ALLOW_INTERNAL_HTTP") == "1"
            if allow_private_http is None
            else bool(allow_private_http)
        )
        base_url = _validate_endpoint(endpoint, allow_private_http=internal_http)
        token = _validate_bearer(bearer_token)
        if connect_timeout <= 0 or read_timeout <= 0 or request_deadline <= 0:
            raise ValueError("invalid_hermes_timeout")

        timeout = httpx.Timeout(
            connect=connect_timeout,
            read=read_timeout,
            write=read_timeout,
            pool=connect_timeout,
        )
        self._client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._sidecar: httpx.Client | None = None
        if sidecar_endpoint is not None:
            sidecar_url = _validate_endpoint(
                sidecar_endpoint,
                allow_private_http=internal_http,
                error_code="invalid_sidecar_endpoint",
            )
            chosen_sidecar_token = (
                sidecar_bearer_token
                if sidecar_bearer_token is not None
                else (sidecar_bearer if sidecar_bearer is not None else token)
            )
            sidecar_token = _validate_bearer(
                chosen_sidecar_token,
                error_code="invalid_sidecar_bearer",
            )
            self._sidecar = httpx.Client(
                base_url=sidecar_url,
                headers={"Authorization": f"Bearer {sidecar_token}"},
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                transport=sidecar_transport,
            )
        self._request_deadline = request_deadline
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout

    @property
    def has_sidecar(self) -> bool:
        return self._sidecar is not None

    def close(self) -> None:
        self._client.close()
        if self._sidecar is not None:
            self._sidecar.close()

    def __enter__(self) -> "HermesRunsClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _fetch_toolsets(self, hermes_payload: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        endpoints = hermes_payload.get("endpoints")
        should_probe = (
            isinstance(endpoints, dict) and "toolsets" in endpoints
        ) or self._sidecar is not None
        if not should_probe:
            return (), ()
        try:
            payload, _ = self._request("GET", "v1/toolsets", expected_status=200)
        except HermesGatewayError:
            return (), ()
        data = payload.get("data")
        if not isinstance(data, list):
            return (), ()
        enabled_sets: list[str] = []
        enabled_tools: list[str] = []
        seen_tools: set[str] = set()
        for entry in data:
            if not isinstance(entry, dict) or entry.get("enabled") is not True:
                continue
            name = entry.get("name")
            if isinstance(name, str) and name:
                enabled_sets.append(name)
            tools = entry.get("tools")
            if isinstance(tools, list):
                for tool in tools:
                    if isinstance(tool, str) and _TOOL_NAME.fullmatch(tool) and tool not in seen_tools:
                        seen_tools.add(tool)
                        enabled_tools.append(tool)
        return tuple(enabled_sets), tuple(enabled_tools)

    def capabilities(self) -> HermesCapabilities:
        payload, _ = self._request("GET", "v1/capabilities", expected_status=200)
        hermes_features = payload.get("features")
        if not isinstance(hermes_features, dict):
            hermes_features = {}
        idempotency = hermes_features.get("runs_idempotency")
        retention = idempotency.get("retention_seconds") if isinstance(idempotency, dict) else None
        if (
            not isinstance(idempotency, dict)
            or idempotency.get("supported") is not True
            or idempotency.get("durable") is not True
            or isinstance(retention, bool)
            or not isinstance(retention, int)
            or not 1 <= retention <= 31 * 24 * 60 * 60
        ):
            raise HermesGatewayError("runtime_idempotency_unavailable")

        toolsets, tools = self._fetch_toolsets(payload)
        merged_features: dict[str, Any] = dict(hermes_features)
        sidecar_connected = False
        source = profile = None
        if self._sidecar is not None:
            sidecar_payload, _ = self._request_on(
                self._sidecar, "GET", "v1/capabilities", expected_status=200
            )
            sidecar_features = sidecar_payload.get("features")
            if not isinstance(sidecar_features, dict):
                raise HermesGatewayError("runtime_malformed_response")
            source = sidecar_features.get("radhouse_source")
            profile = sidecar_features.get("agent_files")
            merged_features.update(sidecar_features)
            sidecar_connected = True

        restriction = merged_features.get("runs_disable_tools")
        allowed = merged_features.get("runs_allowed_tools")
        steering = merged_features.get("runs_steering_receipts")
        documents = merged_features.get("runs_document_scope")
        browser = merged_features.get("runs_browser_view")
        sharing = merged_features.get("runs_file_share")
        control = merged_features.get("runs_browser_control")
        vault = merged_features.get("browser_credential_vault")
        browser_reset = merged_features.get("runs_browser_reset")
        admissions = merged_features.get("admissions_bind")

        identified_steering = (
            isinstance(steering, dict)
            and steering.get("supported") is True
            and steering.get("durable") is True
            and type(steering.get("version")) is int
            and steering["version"] == 1
            and type(steering.get("max_receipts")) is int
            and 1 <= steering["max_receipts"] <= 64
            and steering.get("checkpoint") == "after_tool_batch"
            and type(steering.get("max_extra_model_calls")) is int
            and steering["max_extra_model_calls"] == 0
            and steering.get("applied_evidence") == "completed_provider_response"
        )
        return HermesCapabilities(
            idempotency_retention_seconds=retention,
            disable_tools=isinstance(restriction, dict) and restriction.get("supported") is True,
            allowed_tools=(
                isinstance(allowed, dict)
                and allowed.get("supported") is True
                and type(allowed.get("version")) is int
                and allowed["version"] == 1
                and allowed.get("durable") is True
                and allowed.get("mode") == "exact_subset_of_profile"
                and allowed.get("max_names") == 32
            ),
            guidance_receipts=identified_steering,
            document_scope=(
                isinstance(documents, dict)
                and documents.get("supported") is True
                and documents.get("durable") is True
                and type(documents.get("version")) is int
                and documents["version"] == 1
                and documents.get("scope") == "saved_turn_files"
            ),
            browser_view=(
                isinstance(browser, dict)
                and browser.get("supported") is True
                and type(browser.get("version")) is int
                and browser["version"] == 1
                and browser.get("mode") == "same_session_view_only"
            ),
            browser_network_policy=browser_network_policy(merged_features.get("browser_network_policy")),
            file_share=(
                isinstance(sharing, dict)
                and sharing.get("supported") is True
                and type(sharing.get("version")) is int
                and sharing["version"] == 1
            ),
            browser_files=(
                isinstance(merged_features.get("runs_browser_files"), dict)
                and merged_features["runs_browser_files"].get("supported") is True
                and merged_features["runs_browser_files"].get("version") == 1
            ),
            browser_streaming=(
                isinstance(merged_features.get("runs_browser_streaming"), dict)
                and merged_features["runs_browser_streaming"].get("supported") is True
                and merged_features["runs_browser_streaming"].get("version") == 1
                and merged_features["runs_browser_streaming"].get("mode") == "owner_session"
            ),
            browser_control=(
                isinstance(control, dict)
                and control.get("supported") is True
                and type(control.get("version")) is int
                and control["version"] == 1
                and control.get("mode") == "owner_session"
            ),
            browser_credential_vault=(
                isinstance(vault, dict)
                and vault.get("supported") is True
                and type(vault.get("version")) is int
                and vault["version"] == 1
                and vault.get("scope") == "local_login_only"
            ),
            run_events_sse=hermes_features.get("run_events_sse") is True,
            run_stop=hermes_features.get("run_stop") is True,
            model_options=hermes_features.get("model_options") is True,
            session_model_lock=hermes_features.get("session_model_lock") is True,
            browser_reset=isinstance(browser_reset, dict) and browser_reset.get("supported") is True,
            admissions_bind=isinstance(admissions, dict) and admissions.get("supported") is True,
            source_guide=(isinstance(source, dict) and source.get("supported") is True
                          and type(source.get("version")) is int and source["version"] == 1
                          and "radhouse_source" in tools),
            agent_files=(isinstance(profile, dict) and profile.get("supported") is True
                         and type(profile.get("version")) is int and profile["version"] == 1
                         and sidecar_connected and isinstance(admissions, dict) and admissions.get("supported") is True),
            sidecar_connected=sidecar_connected,
            toolsets=toolsets,
            tools=tools,
        )

    def model_options(self, *, refresh: bool = False) -> dict[str, Any]:
        """Fetch stock Hermes v1.0.0 GET /api/model/options (authenticated providers only)."""
        query = "include_unconfigured=false" + ("&refresh=true" if refresh else "")
        path = f"api/model/options?{query}"
        payload, _ = self._request("GET", path, expected_status=200)
        return payload

    def sync_session_model(
        self,
        session_id: str,
        *,
        model: str | None = None,
        provider: str | None = None,
        model_options: dict[str, Any] | None = None,
        clear: bool = False,
    ) -> dict[str, Any] | None:
        """Explicitly update or clear a session's model lock via POST /api/sessions/{id}/model.

        Per-turn model overrides are sent directly on POST /v1/runs so switching back
        to Default never leaves a stale lock in Hermes SessionDB.
        """
        session_id = _validated_identifier(session_id, "session")
        _validate_model_selection(model, provider, model_options)
        if not clear and model is None and provider is None and model_options is None:
            return None
        body: dict[str, Any] = {}
        if clear and model is None and provider is None and model_options is None:
            body = {"model": None, "provider": None}
        else:
            if model is not None:
                body["model"] = model
            if provider is not None:
                body["provider"] = provider
            if model_options is not None:
                body["model_options"] = model_options
        try:
            payload, _ = self._request(
                "POST", f"api/sessions/{session_id}/model", expected_status=200, body=body
            )
            return payload
        except HermesGatewayError as exc:
            if exc.code == "runtime_run_missing":
                return None
            raise

    def corroborate_admission(self, identifier: str) -> dict[str, Any] | None:
        """Query sidecar GET /v1/admissions/corroborate/{identifier}; returns None on 404."""
        if self._sidecar is None:
            return None
        identifier = _validated_identifier(identifier, "run")
        try:
            payload, _ = self._request_on(
                self._sidecar,
                "GET",
                f"v1/admissions/corroborate/{identifier}",
                expected_status=200,
            )
        except HermesGatewayError as exc:
            if exc.code == "runtime_run_missing":
                return None
            raise
        if payload.get("corroborated") is not True:
            raise HermesGatewayError("runtime_malformed_response")
        session_id = _response_identifier(payload, "session_id")
        dispatch_key = _response_identifier(payload, "dispatch_key")
        run_id = _response_identifier(payload, "run_id")
        admission_id = _response_identifier(payload, "admission_id")
        conversation_id = (
            _response_identifier(payload, "conversation_id")
            if payload.get("conversation_id") is not None
            else session_id
        )
        tools = payload.get("allowed_tools")
        if (
            type(tools) is not list
            or len(tools) > 32
            or any(type(name) is not str or _TOOL_NAME.fullmatch(name) is None for name in tools)
            or len(set(tools)) != len(tools)
        ):
            raise HermesGatewayError("runtime_malformed_response")
        status = _response_state(payload)
        attached = payload.get("attached")
        if type(attached) is not bool:
            raise HermesGatewayError("runtime_malformed_response")
        return {
            "admission_id": admission_id,
            "run_id": run_id,
            "session_id": session_id,
            "conversation_id": conversation_id,
            "dispatch_key": dispatch_key,
            "allowed_tools": tuple(tools),
            "status": status,
            "attached": attached,
        }

    def bind_admission(
        self,
        *,
        session_id: str,
        dispatch_key: str,
        disable_tools: bool = False,
        allowed_tools: tuple[str, ...] = (),
        document_scope_token: str | None = None,
        browser_owner: dict | None = None,
        browser_context: dict | None = None,
        model: str | None = None,
        provider: str | None = None,
        model_options: dict | None = None,
    ) -> dict[str, Any]:
        """Bind a turn's admission in radhouse-sidecard before invoking stock Hermes POST /v1/runs."""
        if self._sidecar is None:
            raise ValueError("sidecar_not_configured")
        body: dict[str, Any] = {
            "session_id": session_id,
            "dispatch_key": dispatch_key,
            "disable_tools": disable_tools,
            "allowed_tools": list(allowed_tools),
        }
        if document_scope_token is not None:
            body["document_scope_token"] = document_scope_token
        if browser_owner is not None:
            body["browser_owner"] = browser_owner
        if browser_context is not None:
            body["browser_context"] = browser_context
        if model is not None or provider is not None or model_options is not None:
            body["radhouse_inference"] = True
            if model is not None:
                body["model"] = model
            if provider is not None:
                body["provider"] = provider
            if model_options is not None:
                body["model_options"] = model_options
        payload, _ = self._request_on(
            self._sidecar,
            "POST",
            "v1/admissions/bind",
            expected_status=200,
            body=body,
        )
        if payload.get("admitted") is not True:
            raise HermesGatewayError("runtime_malformed_response")
        return payload

    def attach_admission(self, *, session_id: str, dispatch_key: str, run_id: str, status: str = "running") -> None:
        if self._sidecar is None:
            return
        try:
            self._request_on(
                self._sidecar,
                "POST",
                "v1/admissions/attach",
                expected_status=200,
                body={"session_id": session_id, "dispatch_key": dispatch_key, "run_id": run_id, "status": status},
            )
        except HermesGatewayError:
            pass

    def release_admission(
        self,
        *,
        session_id: str,
        dispatch_key: str | None = None,
        run_id: str | None = None,
        status: str | None = None,
    ) -> None:
        if self._sidecar is None:
            return
        body: dict[str, Any] = {"session_id": session_id}
        if dispatch_key is not None:
            body["dispatch_key"] = dispatch_key
        if run_id is not None:
            body["run_id"] = run_id
        if status is not None:
            body["status"] = status
        try:
            self._request_on(
                self._sidecar,
                "POST",
                "v1/admissions/release",
                expected_status=200,
                body=body,
            )
        except HermesGatewayError:
            pass

    def sidecar_request(
        self,
        method: str,
        path: str,
        *,
        expected_status: int = 200,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[dict, httpx.Headers]:
        """Issue a control-plane request to radhouse-sidecard (or fallback to primary client if unsplit)."""
        target = self._sidecar if self._sidecar is not None else self._client
        return self._request_on(target, method, path, expected_status=expected_status, body=body, headers=headers)

    def start_or_attach(
        self,
        *,
        input_text: str,
        session_id: str,
        dispatch_key: str,
        instructions: str | None = None,
        disable_tools: bool = False,
        allowed_tools: tuple[str, ...] = (),
        images: tuple[InputFile, ...] = (),
        document_scope_token: str | None = None,
        browser_owner: dict | None = None,
        browser_context: dict | None = None,
        model: str | None = None,
        provider: str | None = None,
        model_options: dict | None = None,
    ) -> HermesDispatch:
        if not input_text or len(input_text.encode("utf-8")) > MAX_INPUT_BYTES:
            raise ValueError("invalid_hermes_input")
        if instructions is not None and (
            type(instructions) is not str or len(instructions.encode("utf-8")) > MAX_INPUT_BYTES
        ):
            raise ValueError("invalid_hermes_instructions")
        _validate_tool_restriction(allowed_tools, disable_tools)
        if document_scope_token is not None and (
            type(document_scope_token) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{43}", document_scope_token) is None
            or disable_tools
            or not {"document_search", "document_read"} <= set(allowed_tools)
        ):
            raise ValueError("invalid_hermes_document_scope")
        _validate_images(images)
        _validate_model_selection(model, provider, model_options)
        if browser_owner is not None:
            if (
                type(browser_owner) is not dict
                or set(browser_owner) != {"principal_id", "conversation_id"}
                or not all(type(v) is str and _IDENTIFIER.fullmatch(v) for v in browser_owner.values())
                or not {"browser_navigate", "browser_snapshot"} <= set(allowed_tools)
            ):
                raise ValueError("invalid_hermes_browser_owner")
        if browser_context is not None:
            if (
                type(browser_context) is not dict
                or browser_owner is None
                or not {"generation", "revision", "lease_id", "owner", "auth_expires_at"} <= set(browser_context)
                or set(browser_context) - {
                    "generation", "revision", "lease_id", "owner", "auth_expires_at",
                    "previous_run_id", "observation_only", "return_to_agent",
                }
                or any(
                    type(browser_context[key]) is not bool
                    for key in ("observation_only", "return_to_agent")
                    if key in browser_context
                )
                or (
                    browser_context.get("observation_only") is True
                    and browser_context.get("return_to_agent") is True
                )
            ):
                raise ValueError("invalid_hermes_browser_context")
        session_id = _validated_identifier(session_id, "session")
        dispatch_key = _validated_identifier(dispatch_key, "dispatch")

        effective_instructions = instructions
        admission: dict[str, Any] | None = None
        if self._sidecar is not None:
            admission = self.bind_admission(
                session_id=session_id,
                dispatch_key=dispatch_key,
                disable_tools=disable_tools,
                allowed_tools=allowed_tools,
                document_scope_token=document_scope_token,
                browser_owner=browser_owner,
                browser_context=browser_context,
                model=model,
                provider=provider,
                model_options=model_options,
            )
            browser_note = admission.get("browser_instructions")
            if isinstance(browser_note, str) and browser_note.strip():
                effective_instructions = (
                    f"{effective_instructions}\n\n{browser_note.strip()}"
                    if effective_instructions
                    else browser_note.strip()
                )

        run_input: Any = (
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": input_text},
                        *[
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{image.media_type};base64,{image.content}",
                                    "detail": "auto",
                                },
                            }
                            for image in images
                        ],
                    ],
                }
            ]
            if images
            else input_text
        )

        body: dict[str, Any] = {
            "input": run_input,
            "session_id": session_id,
        }
        if effective_instructions:
            body["instructions"] = effective_instructions
        if model is not None:
            body["model"] = model
        if provider is not None:
            body["provider"] = provider
        if model_options is not None:
            body["model_options"] = model_options

        # When running against stock unpatched Hermes v1.0.0 + radhouse-sidecard,
        # keep POST /v1/runs strictly to standard Hermes v1.0.0 fields.
        if self._sidecar is None:
            if disable_tools:
                body["disable_tools"] = True
            if allowed_tools:
                body["allowed_tools"] = list(allowed_tools)
            if document_scope_token:
                body["document_scope_token"] = document_scope_token
            if model is not None or provider is not None or model_options is not None:
                body["radhouse_inference"] = True
            if browser_owner is not None:
                body["browser_owner"] = browser_owner
            if browser_context is not None:
                body["browser_context"] = browser_context

        try:
            payload, response_headers = self._request(
                "POST",
                "v1/runs",
                expected_status=202,
                body=body,
                headers={"Idempotency-Key": dispatch_key},
            )
        except HermesGatewayError as exc:
            # P1-2: Release freshly bound (non-replayed) sidecar admissions when Hermes
            # returns definite non-retryable rejections (400/401/403/409/429).
            if (
                admission is not None
                and admission.get("replayed") is False
                and exc.code in {
                    "runtime_request_rejected",
                    "runtime_authentication_failed",
                    "runtime_dispatch_conflict",
                    "runtime_capacity_limited",
                }
            ):
                self.release_admission(
                    session_id=session_id,
                    dispatch_key=dispatch_key,
                    run_id=admission.get("admission_id"),
                    status="failed",
                )
            raise
        replayed = payload.get("replayed")
        header_replayed = response_headers.get("Idempotency-Replayed") == "true"
        if not isinstance(replayed, bool) or header_replayed != replayed:
            raise HermesGatewayError("runtime_response_mismatch")
        status = "queued" if not replayed and payload.get("status") == "started" else _response_state(payload)
        run_id = _response_identifier(payload, "run_id")
        if self._sidecar is not None:
            self.attach_admission(
                session_id=session_id,
                dispatch_key=dispatch_key,
                run_id=run_id,
                status=status,
            )
        return HermesDispatch(
            run_id=run_id,
            session_id=session_id,
            status=status,
            replayed=replayed,
        )

    def _fetch_hermes_status(self, run_id: str) -> HermesRun:
        payload, _ = self._request("GET", f"v1/runs/{run_id}", expected_status=200)
        if _response_identifier(payload, "run_id") != run_id:
            raise HermesGatewayError("runtime_response_mismatch")
        sequence = payload.get("observation_sequence")
        if sequence is not None and (type(sequence) is not int or not 1 <= sequence <= 2**63 - 1):
            raise HermesGatewayError("runtime_malformed_observation")
        output = payload.get("output")
        if output is not None and not isinstance(output, str):
            raise HermesGatewayError("runtime_malformed_response")
        permission = _approval_request(payload, run_id)
        status = _response_state(payload)
        activity = _runtime_activity(payload, run_id, status)
        session_id = _response_identifier(payload, "session_id") if "session_id" in payload else None
        dispatch_key = _response_identifier(payload, "dispatch_key") if "dispatch_key" in payload else None
        tools = payload.get("allowed_tools")
        if tools is not None and (
            type(tools) is not list
            or len(tools) > 32
            or any(type(name) is not str or _TOOL_NAME.fullmatch(name) is None for name in tools)
            or len(set(tools)) != len(tools)
        ):
            raise HermesGatewayError("runtime_malformed_response")
        return HermesRun(
            run_id=run_id,
            status=status,
            output=output,
            permission_request=permission,
            activity=activity,
            observation_sequence=sequence,
            session_id=session_id,
            dispatch_key=dispatch_key,
            allowed_tools=tuple(tools) if tools is not None else None,
        )

    @staticmethod
    def _merge_corroborated(run: HermesRun, corroborated: dict[str, Any]) -> HermesRun:
        if run.session_id is not None and run.session_id not in {
            corroborated["session_id"],
            corroborated["conversation_id"],
        }:
            raise HermesGatewayError("runtime_response_mismatch")
        if run.dispatch_key is not None and run.dispatch_key != corroborated["dispatch_key"]:
            raise HermesGatewayError("runtime_response_mismatch")
        if run.allowed_tools is not None and set(run.allowed_tools) != set(corroborated["allowed_tools"]):
            raise HermesGatewayError("runtime_response_mismatch")
        return HermesRun(
            run_id=run.run_id,
            status=run.status,
            output=run.output,
            permission_request=run.permission_request,
            activity=run.activity,
            observation_sequence=run.observation_sequence,
            session_id=corroborated["session_id"],
            dispatch_key=run.dispatch_key or corroborated["dispatch_key"],
            allowed_tools=run.allowed_tools if run.allowed_tools is not None else corroborated["allowed_tools"],
            conversation_id=corroborated["conversation_id"],
        )

    def status(self, run_id: str) -> HermesRun:
        run_id = _validated_identifier(run_id, "run")
        if self._sidecar is not None and run_id.startswith("adm_"):
            corroborated = self.corroborate_admission(run_id)
            if corroborated is None:
                raise HermesGatewayError("runtime_run_missing")
            if corroborated["attached"] and corroborated["run_id"] != run_id:
                run = self._fetch_hermes_status(corroborated["run_id"])
                return self._merge_corroborated(run, corroborated)
            return HermesRun(
                run_id=corroborated["admission_id"],
                status=corroborated["status"],
                session_id=corroborated["session_id"],
                dispatch_key=corroborated["dispatch_key"],
                allowed_tools=corroborated["allowed_tools"],
                conversation_id=corroborated["conversation_id"],
            )
        run = self._fetch_hermes_status(run_id)
        if (
            self._sidecar is not None
            and run.status not in _TERMINAL_STATES
            and (run.dispatch_key is None or run.allowed_tools is None or run.session_id is None)
        ):
            corroborated = self.corroborate_admission(run_id)
            if corroborated is not None:
                run = self._merge_corroborated(run, corroborated)
        return run

    def stream_events(
        self,
        run_id: str,
        *,
        last_event_id: int | None = None,
        read_timeout: float | None = None,
    ) -> Iterator[HermesRunEvent]:
        """Stream native Hermes v1.0.0 SSE lifecycle events from GET /v1/runs/{run_id}/events."""
        run_id = _validated_identifier(run_id, "run")
        if last_event_id is not None and (isinstance(last_event_id, bool) or not isinstance(last_event_id, int) or last_event_id < 0):
            raise ValueError("invalid_hermes_last_event_id")
        headers = {"Accept": "text/event-stream"}
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        timeout = (
            httpx.Timeout(
                connect=self._connect_timeout,
                read=read_timeout,
                write=self._read_timeout,
                pool=self._connect_timeout,
            )
            if read_timeout is not None
            else None
        )
        path = f"v1/runs/{run_id}/events"
        try:
            stream_kwargs: dict[str, Any] = {"headers": headers}
            if timeout is not None:
                stream_kwargs["timeout"] = timeout
            with self._client.stream("GET", path, **stream_kwargs) as response:
                if response.status_code != 200:
                    raise HermesGatewayError(_status_code(response.status_code, path))
                event_id: int | None = None
                event_name: str | None = None
                data_lines: list[str] = []
                frame_bytes = 0
                for raw_line in response.iter_lines():
                    line = raw_line.rstrip("\r")
                    if not line:
                        if data_lines:
                            parsed_event = _parse_sse_event(
                                run_id,
                                "\n".join(data_lines),
                                frame_id=event_id,
                                frame_event=event_name,
                            )
                            event_id, event_name, data_lines, frame_bytes = None, None, [], 0
                            yield parsed_event
                            if parsed_event.event in _TERMINAL_EVENTS:
                                return
                        else:
                            event_id, event_name, frame_bytes = None, None, 0
                        continue
                    frame_bytes += len(line.encode("utf-8"))
                    if frame_bytes > MAX_RESPONSE_BYTES:
                        raise HermesGatewayError("runtime_response_too_large")
                    if line.startswith(":"):
                        continue
                    if line.startswith("id:"):
                        raw_id = line[3:].strip()
                        if raw_id.isdigit():
                            event_id = int(raw_id)
                    elif line.startswith("event:"):
                        event_name = line[6:].strip() or None
                    elif line.startswith("data:"):
                        chunk = line[5:]
                        if chunk.startswith(" "):
                            chunk = chunk[1:]
                        data_lines.append(chunk)
                if data_lines:
                    yield _parse_sse_event(
                        run_id,
                        "\n".join(data_lines),
                        frame_id=event_id,
                        frame_event=event_name,
                    )
        except HermesGatewayError:
            raise
        except httpx.TimeoutException:
            raise HermesGatewayError("runtime_timeout") from None
        except httpx.RequestError:
            raise HermesGatewayError("runtime_unavailable") from None

    def steer(self, run_id: str, text: str) -> bool:
        run_id = _validated_identifier(run_id, "run")
        if not text.strip() or len(text) > 4096:
            raise ValueError("invalid_guidance")
        payload, _ = self._request(
            "POST", f"v1/runs/{run_id}/steer", expected_status=200, body={"input": text}
        )
        if payload.get("run_id") != run_id or payload.get("accepted") is not True:
            raise HermesGatewayError("runtime_response_mismatch")
        return True

    def approve(self, run_id: str, request_id: str, choice: str) -> bool:
        run_id = _validated_identifier(run_id, "run")
        request_id = _validated_identifier(request_id, "approval")
        if choice not in {"once", "deny"}:
            raise ValueError("invalid_approval_choice")
        payload, _ = self._request(
            "POST",
            f"v1/runs/{run_id}/approval",
            expected_status=200,
            body={"request_id": request_id, "choice": choice},
        )
        if (
            payload.get("run_id") != run_id
            or payload.get("request_id") != request_id
            or payload.get("choice") != choice
            or type(payload.get("resolved")) is not int
            or payload["resolved"] != 1
        ):
            raise HermesGatewayError("runtime_response_mismatch")
        return True

    def stop(self, run_id: str) -> HermesRun:
        """Trustworthy run cancellation via native Hermes v1.0.0 POST /v1/runs/{run_id}/stop."""
        run_id = _validated_identifier(run_id, "run")
        payload, _ = self._request(
            "POST", f"v1/runs/{run_id}/stop", expected_status=200, body={}
        )
        if _response_identifier(payload, "run_id") != run_id:
            raise HermesGatewayError("runtime_response_mismatch")
        output = payload.get("output")
        if output is not None and not isinstance(output, str):
            raise HermesGatewayError("runtime_malformed_response")
        return HermesRun(run_id=run_id, status=_response_state(payload), output=output)

    def _request(
        self,
        method: str,
        path: str,
        *,
        expected_status: int,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[dict, httpx.Headers]:
        return self._request_on(
            self._client, method, path, expected_status=expected_status, body=body, headers=headers
        )

    def _request_on(
        self,
        client: httpx.Client,
        method: str,
        path: str,
        *,
        expected_status: int,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[dict, httpx.Headers]:
        deadline = time.monotonic() + self._request_deadline
        try:
            with client.stream(method, path, json=body, headers=headers) as response:
                data = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() >= deadline:
                        raise HermesGatewayError("runtime_timeout")
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE_BYTES:
                        raise HermesGatewayError("runtime_response_too_large")
                if response.status_code != expected_status:
                    if response.status_code == 409 and path in {"v1/runs", "v1/admissions/bind"} and body is not None:
                        _maybe_raise_admission_rejection(data, body)
                    raise HermesGatewayError(_status_code(response.status_code, path))
        except HermesGatewayError:
            raise
        except httpx.TimeoutException:
            raise HermesGatewayError("runtime_timeout") from None
        except httpx.RequestError:
            raise HermesGatewayError("runtime_unavailable") from None

        try:
            payload = json.loads(data, object_pairs_hook=_unique_fields)
        except (UnicodeDecodeError, ValueError):
            raise HermesGatewayError("runtime_malformed_response") from None
        if not isinstance(payload, dict):
            raise HermesGatewayError("runtime_malformed_response")
        return payload, response.headers


def _maybe_raise_admission_rejection(data: bytearray, body: dict[str, object]) -> None:
    try:
        rejection = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return
    if type(rejection) is not dict or set(rejection) != {"error", "admitted"} or rejection["admitted"] is not False:
        return
    error = rejection["error"]
    if (
        body.get("radhouse_inference") is True
        and type(error) is str
        and error in {
            "inference_catalog_unavailable",
            "inference_selection_changed",
            "inference_selection_invalid",
            "inference_model_unavailable",
            "inference_thinking_unavailable",
        }
    ):
        raise HermesInferenceAdmissionRejected(error)
    if body.get("browser_context") is not None and error == "browser_context_rejected":
        raise HermesBrowserAdmissionRejected("browser_context_changed")


def _parse_sse_event(
    expected_run_id: str,
    raw_data: str,
    *,
    frame_id: int | None = None,
    frame_event: str | None = None,
) -> HermesRunEvent:
    try:
        payload = json.loads(raw_data, object_pairs_hook=_unique_fields)
    except (UnicodeDecodeError, ValueError):
        raise HermesGatewayError("runtime_malformed_response") from None
    if not isinstance(payload, dict):
        raise HermesGatewayError("runtime_malformed_response")
    event_name = payload.get("event") or frame_event
    if not isinstance(event_name, str) or not event_name:
        raise HermesGatewayError("runtime_malformed_response")
    run_id = payload.get("run_id")
    if run_id is not None and run_id != expected_run_id:
        raise HermesGatewayError("runtime_response_mismatch")
    seq_raw = payload.get("seq", frame_id)
    seq = seq_raw if type(seq_raw) is int and seq_raw >= 0 else frame_id
    delta = payload.get("delta") if isinstance(payload.get("delta"), str) else None
    text = payload.get("text") if isinstance(payload.get("text"), str) else None
    output = payload.get("output") if isinstance(payload.get("output"), str) else None
    error = payload.get("error") if isinstance(payload.get("error"), str) else None
    ts_raw = payload.get("timestamp")
    timestamp = float(ts_raw) if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool) and math.isfinite(ts_raw) else None
    status_candidate = payload.get("status")
    if status_candidate is None and event_name.startswith("run."):
        suffix = event_name.removeprefix("run.")
        if suffix in _STATES:
            status_candidate = suffix
    status: HermesState | None = status_candidate if isinstance(status_candidate, str) and status_candidate in _STATES else None
    return HermesRunEvent(
        event=event_name,
        run_id=expected_run_id,
        seq=seq,
        delta=delta,
        text=text,
        output=output,
        status=status,
        error=error,
        timestamp=timestamp,
        data=payload,
    )


def _unique_fields(pairs):
    value = {}
    for name, part in pairs:
        if name in value:
            raise ValueError("duplicate_runtime_field")
        value[name] = part
    return value


def browser_network_policy(value):
    """Only the fixed informational policy; malformed evidence stays unknown."""
    if type(value) is not dict or set(value) != {
        "schema", "verified", "source", "verified_at", "enforcement", "allowed", "denied",
    }:
        return None
    if (
        value["schema"] != "radhouse.browser-network-policy.v1"
        or type(value["verified"]) is not bool
        or value["enforcement"] not in {"vm_firewall", "browser_namespace_public_proxy"}
    ):
        return None
    if not _valid_policy_summaries(value):
        return None
    stamp = value["verified_at"]
    if not _valid_policy_timestamp(stamp):
        return None
    if value["verified"] and (not value["source"] or stamp is None):
        return None
    return {**value, "allowed": list(value["allowed"]), "denied": list(value["denied"])}


def _validated_identifier(value: str, kind: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"invalid_hermes_{kind}_id")
    return value


def _response_identifier(payload: dict, name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise HermesGatewayError("runtime_malformed_response")
    return value


def _response_state(payload: dict) -> HermesState:
    value = payload.get("status")
    if not isinstance(value, str) or value not in _STATES:
        raise HermesGatewayError("runtime_malformed_response")
    return value


def _status_code(status: int, path: str) -> str:
    if status in {401, 403}:
        return "runtime_authentication_failed"
    if status == 400:
        return "runtime_request_rejected"
    if status == 404:
        return "runtime_run_missing"
    if status == 409 and path in {"v1/runs", "v1/admissions/bind"}:
        return "runtime_dispatch_conflict"
    if status == 409:
        return "runtime_conflict"
    if status == 429:
        return "runtime_capacity_limited"
    return "runtime_unexpected_status"


def _validate_model_selection(model, provider, model_options) -> None:
    for value in (model, provider):
        if value is not None and (
            type(value) is not str or not value or len(value) > 512 or any(ord(c) < 32 for c in value)
        ):
            raise ValueError("invalid_hermes_model")
    if model_options is not None and (
        type(model_options) is not dict
        or set(model_options) - {"reasoning"}
        or type(model_options.get("reasoning")) is not dict
        or set(model_options["reasoning"]) - {"enabled", "effort"}
        or type(model_options["reasoning"].get("enabled")) is not bool
        or (
            "effort" in model_options["reasoning"]
            and (
                type(model_options["reasoning"]["effort"]) is not str
                or len(model_options["reasoning"]["effort"]) > 32
            )
        )
    ):
        raise ValueError("invalid_hermes_model_options")


def _validate_images(images):
    if (
        type(images) is not tuple
        or len(images) > 4
        or any(not isinstance(image, InputFile) or not image.is_image or image.encoding != "base64" for image in images)
    ):
        raise ValueError("invalid_hermes_images")
    try:
        image_bytes = tuple(image.bytes() for image in images)
    except Rejected:
        raise ValueError("invalid_hermes_images") from None
    if (
        sum(map(len, image_bytes)) > 8 * 1024 * 1024
        or any(len(data) > 4 * 1024 * 1024 for data in image_bytes)
        or any(image.sha256 != hashlib.sha256(data).hexdigest() for image, data in zip(images, image_bytes))
    ):
        raise ValueError("invalid_hermes_images")


def _approval_request(payload, run_id):
    permission = None
    if payload.get("status") == "waiting_for_approval":
        value = payload.get("approval")
        if not isinstance(value, dict):
            raise HermesGatewayError("runtime_malformed_response")
        request_id = _response_identifier(value, "request_id")
        command = value.get("command")
        if not isinstance(command, str) or not command or len(command.encode()) > 8192:
            raise HermesGatewayError("runtime_malformed_response")
        permission = {"request_id": request_id, "command": command, "run_id": run_id}
    return permission


def _runtime_activity(payload, run_id, status):
    event = payload.get("last_event")
    updated_at = payload.get("updated_at")
    created_at = payload.get("created_at")
    if event is not None and not isinstance(event, str):
        raise HermesGatewayError("runtime_malformed_response")
    if any(isinstance(value, bool) for value in (updated_at, created_at)) or any(
        value is not None and not isinstance(value, (int, float)) for value in (updated_at, created_at)
    ):
        raise HermesGatewayError("runtime_malformed_response")
    label = _ACTIVITY_LABELS.get(event or "")
    if label is None:
        label = {
            "queued": "Waiting to start",
            "running": "Working on the assignment",
            "waiting_for_approval": "Waiting for your permission decision",
            "stopping": "Stopping the active work",
            "completed": "Completed the assignment",
            "failed": "The runtime reported a failure",
            "cancelled": "The work was cancelled",
            "interrupted": "The runtime was interrupted",
        }[status]
        event = status
    timestamp = next(
        (
            value
            for value in (updated_at, created_at)
            if value is not None and math.isfinite(value) and 0 < value < 4_102_444_800
        ),
        0,
    )
    return RuntimeActivity(run_id, event, label, int(timestamp))


def _validate_tool_restriction(allowed_tools, disable_tools):
    if type(disable_tools) is not bool or type(allowed_tools) is not tuple or len(allowed_tools) > 32:
        raise ValueError("invalid_hermes_tools")
    if disable_tools and allowed_tools:
        raise ValueError("invalid_hermes_tools")
    if any(type(name) is not str or _TOOL_NAME.fullmatch(name) is None for name in allowed_tools) or len(
        set(allowed_tools)
    ) != len(allowed_tools):
        raise ValueError("invalid_hermes_tools")


def _valid_policy_summaries(value):
    for key in ("allowed", "denied"):
        items = value[key]
        if type(items) is not list or len(items) > 16 or any(
            type(item) is not str or not 1 <= len(item) <= 256 or any(not 32 <= ord(c) < 127 for c in item)
            for item in items
        ):
            return False
    source = value["source"]
    return source is None or (
        type(source) is str and 1 <= len(source) <= 256 and all(32 <= ord(c) < 127 for c in source)
    )


def _valid_policy_timestamp(stamp):
    if stamp is None:
        return True
    if type(stamp) is not str or len(stamp) > 64 or any(not 32 <= ord(c) < 127 for c in stamp):
        return False
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.timestamp() <= time.time() + 300
