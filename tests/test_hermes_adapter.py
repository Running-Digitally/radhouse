"""Unit tests for HermesRunsClient speaking stock Hermes v1.0.0 + radhouse-sidecard."""
import base64
import hashlib
import json

import httpx
import pytest

from radhouse.chat.types import InputFile
from radhouse.integrations.hermes import (
    HermesBrowserAdmissionRejected,
    HermesCapabilities,
    HermesDispatch,
    HermesGatewayError,
    HermesInferenceAdmissionRejected,
    HermesRun,
    HermesRunEvent,
    HermesRunsClient,
    MAX_RESPONSE_BYTES,
    RuntimeActivity,
)


def client_for(handler, *, bearer="secret", sidecar_handler=None, sidecar_bearer="sidecar-secret", allow_private_http=False):
    kwargs = {
        "transport": httpx.MockTransport(handler),
        "allow_private_http": allow_private_http,
    }
    if sidecar_handler is not None:
        kwargs["sidecar_endpoint"] = "http://127.0.0.1:8643"
        kwargs["sidecar_bearer_token"] = sidecar_bearer
        kwargs["sidecar_transport"] = httpx.MockTransport(sidecar_handler)
    return HermesRunsClient("http://127.0.0.1:8642", bearer, **kwargs)


def test_steering_and_approval_target_exact_run_and_single_request():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/steer"):
            return httpx.Response(200, json={"object": "hermes.run.steer", "run_id": "run-1", "accepted": True})
        return httpx.Response(200, json={
            "object": "hermes.run.approval_response", "run_id": "run-1", "request_id": "apr-1", "choice": "once", "resolved": 1
        })

    with client_for(handler) as gateway:
        assert gateway.steer("run-1", "Focus on tests.") is True
        assert gateway.approve("run-1", "apr-1", "once") is True
        with pytest.raises(ValueError, match="invalid_approval_choice"):
            gateway.approve("run-1", "apr-1", "always")
    assert seen == [
        ("POST", "/v1/runs/run-1/steer", {"input": "Focus on tests."}),
        ("POST", "/v1/runs/run-1/approval", {"request_id": "apr-1", "choice": "once"}),
    ]


def test_approval_status_keeps_only_bounded_action_identity():
    with client_for(lambda _: httpx.Response(200, json={
        "run_id": "run-1", "status": "waiting_for_approval",
        "approval": {"request_id": "apr-1", "command": "git status", "extra": "ignored"},
    })) as gateway:
        run = gateway.status("run-1")
    assert run.permission_request == {"request_id": "apr-1", "command": "git status", "run_id": "run-1"}


def test_pollable_status_exposes_only_allowlisted_activity_label():
    with client_for(lambda _: httpx.Response(200, json={
        "run_id": "run-1", "status": "running", "last_event": "tool.started",
        "updated_at": 1700000123.9,
    })) as gateway:
        run = gateway.status("run-1")
    assert run.activity == RuntimeActivity("run-1", "tool.started", "Using an assigned tool", 1700000123)


@pytest.mark.parametrize("field,value", [
    ("last_event", 42), ("updated_at", True), ("created_at", "1700000000"),
])
def test_malformed_runtime_activity_metadata_fails_closed(field, value):
    with client_for(lambda _: httpx.Response(200, json={"run_id": "run-1", "status": "running", field: value})) as gateway:
        with pytest.raises(HermesGatewayError, match="runtime_malformed_response"):
            gateway.status("run-1")


def test_start_and_identical_replay_use_the_pinned_runs_contract():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.headers.get("Idempotency-Key"), json.loads(request.content)))
        replayed = len(calls) > 1
        return httpx.Response(
            202,
            headers={"Idempotency-Replayed": "true" if replayed else "false"},
            json={"run_id": "run_1", "status": "running" if replayed else "started", "replayed": replayed},
        )

    with client_for(handler) as gateway:
        first = gateway.start_or_attach(
            input_text="Research a synthetic topic.",
            instructions="Stay concise.",
            session_id="session-1",
            dispatch_key="dispatch-1",
        )
        second = gateway.start_or_attach(
            input_text="Research a synthetic topic.",
            instructions="Stay concise.",
            session_id="session-1",
            dispatch_key="dispatch-1",
        )
    assert first == HermesDispatch("run_1", "session-1", "queued", False)
    assert second == HermesDispatch("run_1", "session-1", "running", True)
    assert calls[0][3]["instructions"] == "Stay concise."


def test_verified_screenshot_is_sent_as_one_native_multimodal_user_message():
    raw = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    image = InputFile(
        name="screen.png",
        media_type="image/png",
        encoding="base64",
        content=base64.b64encode(raw).decode("ascii"),
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(202, headers={"Idempotency-Replayed": "false"}, json={"run_id": "run_img", "status": "started", "replayed": False})

    with client_for(handler) as gateway:
        gateway.start_or_attach(input_text="Check this layout.", images=(image,), session_id="s-1", dispatch_key="d-1")
    assert bodies[0]["input"][0]["role"] == "user"
    assert bodies[0]["input"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_merges_stock_hermes_v1_capabilities_toolsets_and_sidecar_capabilities():
    seen_hermes = []
    seen_sidecar = []

    def hermes_handler(request):
        seen_hermes.append((request.method, request.url.path))
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={
                "object": "hermes.api_server.capabilities",
                "platform": "hermes-agent",
                "features": {
                    "runs_idempotency": {"supported": True, "durable": True, "retention_seconds": 86400},
                    "run_events_sse": True,
                    "run_stop": True,
                    "model_options": True,
                    "session_model_lock": True,
                },
                "endpoints": {
                    "toolsets": {"method": "GET", "path": "/v1/toolsets"},
                    "run_events": {"method": "GET", "path": "/v1/runs/{run_id}/events"},
                    "run_stop": {"method": "POST", "path": "/v1/runs/{run_id}/stop"},
                },
            })
        if request.url.path == "/v1/toolsets":
            return httpx.Response(200, json={
                "object": "list",
                "data": [
                    {"name": "radhouse", "enabled": True, "tools": ["browser_navigate", "document_read"]},
                    {"name": "browser", "enabled": False, "tools": ["browser_navigate"]},
                ],
            })
        return httpx.Response(404)

    def sidecar_handler(request):
        seen_sidecar.append((request.method, request.url.path, request.headers.get("Authorization")))
        return httpx.Response(200, json={
            "object": "radhouse.sidecar.capabilities",
            "features": {
                "runs_disable_tools": {"supported": True, "version": 1},
                "runs_allowed_tools": {"supported": True, "durable": True, "version": 1, "mode": "exact_subset_of_profile", "max_names": 32},
                "runs_document_scope": {"supported": True, "durable": True, "version": 1, "scope": "saved_turn_files"},
                "runs_file_share": {"supported": True, "version": 1},
                "runs_browser_view": {"supported": True, "version": 1, "mode": "same_session_view_only"},
                "runs_browser_control": {"supported": True, "version": 1, "mode": "owner_session"},
                "runs_browser_streaming": {"supported": True, "version": 1, "mode": "owner_session"},
                "runs_browser_files": {"supported": True, "version": 1},
                "runs_browser_reset": {"supported": True, "version": 1},
                "browser_credential_vault": {"supported": True, "version": 1, "scope": "local_login_only"},
                "admissions_bind": {"supported": True, "version": 1},
            },
        })

    with client_for(hermes_handler, sidecar_handler=sidecar_handler) as gateway:
        caps = gateway.capabilities()

    assert caps.idempotency_retention_seconds == 86400
    assert caps.disable_tools is True
    assert caps.allowed_tools is True
    assert caps.document_scope is True
    assert caps.file_share is True
    assert caps.browser_view is True
    assert caps.browser_control is True
    assert caps.browser_streaming is True
    assert caps.browser_files is True
    assert caps.browser_reset is True
    assert caps.browser_credential_vault is True
    assert caps.run_events_sse is True
    assert caps.run_stop is True
    assert caps.model_options is True
    assert caps.session_model_lock is True
    assert caps.admissions_bind is True
    assert caps.sidecar_connected is True
    assert caps.toolsets == ("radhouse",)
    assert caps.tools == ("browser_navigate", "document_read")
    assert seen_hermes == [("GET", "/v1/capabilities"), ("GET", "/v1/toolsets")]
    assert seen_sidecar == [("GET", "/v1/capabilities", "Bearer sidecar-secret")]


def test_sidecar_bind_precedes_stock_hermes_runs_and_strips_nonstandard_fields():
    events = []

    def sidecar_handler(request):
        body = json.loads(request.content)
        events.append(("sidecar", request.url.path, body))
        if request.url.path == "/v1/admissions/bind":
            return httpx.Response(200, json={
                "admitted": True,
                "replayed": False,
                "admission_id": "adm_1",
                "session_id": body["session_id"],
                "dispatch_key": body["dispatch_key"],
                "browser_instructions": "Firewall snapshot: verified=true",
            })
        if request.url.path == "/v1/admissions/attach":
            return httpx.Response(200, json={"attached": True, "run_id": body["run_id"]})
        return httpx.Response(404)

    def hermes_handler(request):
        body = json.loads(request.content)
        events.append(("hermes", request.url.path, body))
        if request.url.path == "/api/sessions/session-1/model":
            # Simulate brand-new session not yet in SessionDB (404 tolerated cleanly).
            return httpx.Response(404, json={"error": "session_not_found"})
        if request.url.path == "/v1/runs":
            return httpx.Response(
                202,
                headers={"Idempotency-Replayed": "false"},
                json={"run_id": "run_v1", "status": "started", "replayed": False},
            )
        return httpx.Response(404)

    with client_for(hermes_handler, sidecar_handler=sidecar_handler) as gateway:
        dispatch = gateway.start_or_attach(
            input_text="Summarize the quarterly note.",
            instructions="Use document_read to inspect attached originals.",
            session_id="session-1",
            dispatch_key="dispatch-1",
            allowed_tools=("document_search", "document_read", "browser_navigate", "browser_snapshot"),
            document_scope_token="A" * 43,
            browser_owner={"principal_id": "alice", "conversation_id": "conv-1"},
            model="gpt-6.1-sol",
            provider="openai",
            model_options={"reasoning": {"enabled": True, "effort": "high"}},
        )

    assert dispatch == HermesDispatch("run_v1", "session-1", "queued", False)
    # P1-9: per-turn model overrides are sent on POST /v1/runs without locking SessionDB via /api/sessions/{id}/model.
    assert [e[:2] for e in events] == [
        ("sidecar", "/v1/admissions/bind"),
        ("hermes", "/v1/runs"),
        ("sidecar", "/v1/admissions/attach"),
    ]
    hermes_run_body = events[1][2]
    assert set(hermes_run_body) == {"input", "session_id", "instructions", "model", "provider", "model_options"}
    assert hermes_run_body["input"] == "Summarize the quarterly note."
    assert "Use document_read" in hermes_run_body["instructions"]
    assert "Firewall snapshot: verified=true" in hermes_run_body["instructions"]
    for nonstandard in ("allowed_tools", "disable_tools", "document_scope_token", "browser_owner", "browser_context", "radhouse_inference"):
        assert nonstandard not in hermes_run_body


def test_sidecar_409_rejections_halt_before_calling_hermes():
    hermes_called = []

    def hermes_handler(request):
        hermes_called.append(request.url.path)
        return httpx.Response(500)

    with client_for(
        hermes_handler,
        sidecar_handler=lambda _: httpx.Response(409, json={"error": "inference_model_unavailable", "admitted": False}),
    ) as gateway:
        with pytest.raises(HermesInferenceAdmissionRejected, match="inference_model_unavailable"):
            gateway.start_or_attach(
                input_text="Hi", session_id="s-1", dispatch_key="d-1", disable_tools=True,
                model="gone", provider="openai",
            )

    with client_for(
        hermes_handler,
        sidecar_handler=lambda _: httpx.Response(409, json={"error": "browser_context_rejected", "admitted": False}),
    ) as gateway:
        with pytest.raises(HermesBrowserAdmissionRejected, match="browser_context_changed"):
            gateway.start_or_attach(
                input_text="Browse",
                session_id="s-1",
                dispatch_key="d-2",
                allowed_tools=("browser_navigate", "browser_snapshot"),
                browser_owner={"principal_id": "alice", "conversation_id": "c-1"},
                browser_context={
                    "generation": "g1", "revision": 1, "lease_id": "l1",
                    "owner": {"principal_id": "alice"}, "auth_expires_at": 9999999999,
                },
            )
    assert hermes_called == []


def test_native_sse_stream_events_parses_deltas_tool_progress_and_terminal_completion():
    seen_headers = []
    sse_payload = (
        ": open\n\n"
        'id: 1\ndata: {"event":"tool.started","run_id":"run_sse","seq":1,"tool":"document_read","timestamp":1000.1}\n\n'
        ": keepalive\n\n"
        'id: 2\ndata: {"event":"message.delta","run_id":"run_sse","seq":2,"delta":"Hello "}\n\n'
        'id: 3\ndata: {"event":"message.delta","run_id":"run_sse","seq":3,"delta":"world!"}\n\n'
        'id: 4\ndata: {"event":"run.completed","run_id":"run_sse","seq":4,"output":"Hello world!","completed":true}\n\n'
        ": stream closed\n\n"
    )

    def handler(request):
        seen_headers.append(dict(request.headers))
        assert request.url.path == "/v1/runs/run_sse/events"
        return httpx.Response(200, content=sse_payload.encode("utf-8"), headers={"content-type": "text/event-stream"})

    with client_for(handler) as gateway:
        events = list(gateway.stream_events("run_sse", last_event_id=0))

    assert seen_headers[0]["accept"] == "text/event-stream"
    assert seen_headers[0]["last-event-id"] == "0"
    assert [e.event for e in events] == ["tool.started", "message.delta", "message.delta", "run.completed"]
    assert "".join(e.delta for e in events if e.delta) == "Hello world!"
    assert events[-1] == HermesRunEvent(
        event="run.completed",
        run_id="run_sse",
        seq=4,
        output="Hello world!",
        status="completed",
        data={"event": "run.completed", "run_id": "run_sse", "seq": 4, "output": "Hello world!", "completed": True},
    )


def test_status_and_stop_target_only_the_recorded_run():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"run_id": "run-1", "status": "stopping"})
        return httpx.Response(200, json={"run_id": "run-1", "status": "cancelled", "output": "partial"})

    with client_for(handler) as gateway:
        stopped = gateway.stop("run-1")
        status = gateway.status("run-1")
    assert stopped == HermesRun("run-1", "stopping")
    assert status.status == "cancelled" and status.output == "partial"
    assert seen == [("POST", "/v1/runs/run-1/stop"), ("GET", "/v1/runs/run-1")]


@pytest.mark.parametrize("status,code", [
    (401, "runtime_authentication_failed"),
    (403, "runtime_authentication_failed"),
    (400, "runtime_request_rejected"),
    (404, "runtime_run_missing"),
    (409, "runtime_dispatch_conflict"),
    (429, "runtime_capacity_limited"),
    (302, "runtime_unexpected_status"),
])
def test_refusals_are_sanitized_and_redirects_are_not_followed(status, code):
    with client_for(lambda _: httpx.Response(status, text="secret upstream trace")) as gateway:
        with pytest.raises(HermesGatewayError) as caught:
            gateway.start_or_attach(input_text="safe", session_id="session-01", dispatch_key="dispatch-01")
    assert str(caught.value) == code
    assert "secret" not in str(caught.value)


def test_oversized_response_is_rejected_before_json_parsing():
    with client_for(lambda _: httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1))) as gateway:
        with pytest.raises(HermesGatewayError, match="runtime_response_too_large"):
            gateway.status("run-1")


@pytest.mark.parametrize("endpoint", [
    "ftp://127.0.0.1:8642",
    "http://user:password@127.0.0.1:8642",
    "http://127.0.0.1:8642/base",
    "http://127.0.0.1:8642/?token=secret",
    "http://192.0.2.10:8642",
    "http://gateway.internal:8642",
])
def test_endpoint_must_be_a_plain_http_origin(endpoint):
    with pytest.raises(ValueError, match="invalid_hermes_endpoint"):
        HermesRunsClient(endpoint, "secret", transport=httpx.MockTransport(lambda _: None))


def test_https_and_explicit_internal_docker_http_origins():
    with HermesRunsClient("https://hermes.example", "secret", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))) as gw:
        assert gw.has_sidecar is False
    with HermesRunsClient(
        "http://hermes-v1:8642", "secret",
        sidecar_endpoint="http://radhouse-sidecar:8643",
        sidecar_bearer_token="sidecar-secret",
        allow_private_http=True,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
        sidecar_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
    ) as gw:
        assert gw.has_sidecar is True


@pytest.mark.parametrize("status_code,expected_error", [
    (400, "runtime_request_rejected"),
    (401, "runtime_authentication_failed"),
    (403, "runtime_authentication_failed"),
    (409, "runtime_dispatch_conflict"),
    (429, "runtime_capacity_limited"),
])
def test_p1_2_releases_non_replayed_admission_on_definite_hermes_rejection(status_code, expected_error):
    releases = []

    def sidecar_handler(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/admissions/bind":
            return httpx.Response(200, json={
                "admitted": True, "replayed": False, "admission_id": "adm_reject_1",
                "session_id": body["session_id"], "dispatch_key": body["dispatch_key"],
            })
        if request.url.path == "/v1/admissions/release":
            releases.append(body)
            return httpx.Response(200, json={"released": True, "session_id": body["session_id"]})
        return httpx.Response(404)

    with client_for(lambda _: httpx.Response(status_code), sidecar_handler=sidecar_handler) as gw:
        with pytest.raises(HermesGatewayError, match=expected_error):
            gw.start_or_attach(input_text="Hi", session_id="s-1", dispatch_key="d-1", disable_tools=True)

    assert releases == [{"session_id": "s-1", "dispatch_key": "d-1", "run_id": "adm_reject_1", "status": "failed"}]


def test_p1_2_does_not_release_replayed_or_ambiguous_5xx_admission():
    releases = []
    replayed_flag = [False]

    def sidecar_handler(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/admissions/bind":
            return httpx.Response(200, json={
                "admitted": True, "replayed": replayed_flag[0], "admission_id": "adm_keep_1",
                "session_id": body["session_id"], "dispatch_key": body["dispatch_key"],
            })
        if request.url.path == "/v1/admissions/release":
            releases.append(body)
            return httpx.Response(200, json={"released": True})
        return httpx.Response(404)

    # 503 is ambiguous (Hermes may have started the run) -> do NOT release.
    with client_for(lambda _: httpx.Response(503), sidecar_handler=sidecar_handler) as gw:
        with pytest.raises(HermesGatewayError, match="runtime_unexpected_status"):
            gw.start_or_attach(input_text="Hi", session_id="s-1", dispatch_key="d-1", disable_tools=True)
    assert releases == []

    # Replayed admission + 409 -> do NOT release an already-active admission!
    replayed_flag[0] = True
    with client_for(lambda _: httpx.Response(409), sidecar_handler=sidecar_handler) as gw:
        with pytest.raises(HermesGatewayError, match="runtime_dispatch_conflict"):
            gw.start_or_attach(input_text="Hi", session_id="s-1", dispatch_key="d-1", disable_tools=True)
    assert releases == []


def test_p1_9_switching_back_to_default_omits_model_without_locking_session_db():
    hermes_calls = []

    def hermes_handler(request):
        hermes_calls.append((request.method, request.url.path, json.loads(request.content)))
        rid = f"run_{len(hermes_calls)}"
        return httpx.Response(202, headers={"Idempotency-Replayed": "false"}, json={"run_id": rid, "status": "started", "replayed": False})

    def sidecar_handler(request):
        body = json.loads(request.content)
        if request.url.path == "/v1/admissions/bind":
            return httpx.Response(200, json={"admitted": True, "replayed": False, "admission_id": "adm_m1", "session_id": body["session_id"], "dispatch_key": body["dispatch_key"]})
        return httpx.Response(200, json={"attached": True})

    with client_for(hermes_handler, sidecar_handler=sidecar_handler) as gw:
        gw.start_or_attach(
            input_text="Turn 1 override", session_id="sess-m", dispatch_key="d-1", disable_tools=True,
            model="gpt-6.1-terra", provider="openai", model_options={"reasoning": {"enabled": True, "effort": "high"}},
        )
        gw.start_or_attach(
            input_text="Turn 2 default", session_id="sess-m", dispatch_key="d-2", disable_tools=True,
        )

    assert [c[:2] for c in hermes_calls] == [("POST", "/v1/runs"), ("POST", "/v1/runs")]
    assert hermes_calls[0][2]["model"] == "gpt-6.1-terra"
    assert hermes_calls[0][2]["provider"] == "openai"
    assert "model" not in hermes_calls[1][2]
    assert "provider" not in hermes_calls[1][2]
    assert "model_options" not in hermes_calls[1][2]


def test_model_options_requests_include_unconfigured_false():
    seen_urls = []

    def handler(request):
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"provider": "openai", "model": "gpt-6.1-sol", "providers": []})

    with client_for(handler) as gw:
        gw.model_options()
        gw.model_options(refresh=True)

    assert seen_urls == [
        "http://127.0.0.1:8642/api/model/options?include_unconfigured=false",
        "http://127.0.0.1:8642/api/model/options?include_unconfigured=false&refresh=true",
    ]
