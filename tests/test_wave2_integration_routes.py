"""End-to-end Wave-2/Wave-3 integration route checks (SSE streaming, mid-stream re-auth, Stop, Browser Reset, Sidecar main wiring)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx

from radhouse.auth.local import LocalAuthService, provision_local_user
from radhouse.chat.app import create_app
from radhouse.chat.browser import BrowserSessionService
from radhouse.chat.main import app_factory
from radhouse.chat.service import ChatService
from radhouse.chat.store import ChatStore
from radhouse.integrations.hermes import HermesRunsClient
from tests.test_browser_session_web import CONTROL, HEADERS, Auth, Native
from tests.test_minimal_chat import SyntheticAuth


def _streaming_hermes_client():
    calls: list[tuple[str, str, dict | None, dict[str, str]]] = []
    state = {"status": "running", "output": None, "stop_called": False}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, path, body, dict(request.headers)))
        if request.method == "GET" and path == "/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "object": "hermes.api_server.capabilities",
                    "platform": "hermes-agent",
                    "features": {
                        "runs_idempotency": {"supported": True, "durable": True, "retention_seconds": 3600},
                        "runs_disable_tools": {"supported": True},
                        "run_events_sse": True,
                        "run_stop": True,
                    },
                    "endpoints": {
                        "run_events": {"method": "GET", "path": "/v1/runs/{run_id}/events"},
                        "run_stop": {"method": "POST", "path": "/v1/runs/{run_id}/stop"},
                    },
                },
            )
        if request.method == "POST" and path == "/v1/runs":
            return httpx.Response(
                202,
                headers={"Idempotency-Replayed": "false"},
                json={"run_id": "run-sse-1", "session_id": body["session_id"], "status": "started", "replayed": False},
            )
        if request.method == "POST" and path == "/v1/runs/run-sse-1/stop":
            state["stop_called"] = True
            state["status"] = "cancelled"
            state["output"] = "Partial answer"
            return httpx.Response(
                200,
                json={"run_id": "run-sse-1", "status": "cancelled", "output": "Partial answer"},
            )
        if request.method == "GET" and path == "/v1/runs/run-sse-1/events":
            sse_body = (
                ": open\n\n"
                'id: 1\nevent: message.delta\ndata: {"event":"message.delta","run_id":"run-sse-1","seq":1,"delta":"Hello "}\n\n'
                'id: 2\nevent: message.delta\ndata: {"event":"message.delta","run_id":"run-sse-1","seq":2,"delta":"world"}\n\n'
                'id: 3\nevent: run.completed\ndata: {"event":"run.completed","run_id":"run-sse-1","seq":3,"status":"completed","output":"Hello world","completed":true}\n\n'
            )
            return httpx.Response(
                200,
                content=sse_body.encode("utf-8"),
                headers={"Content-Type": "text/event-stream"},
            )
        if request.method == "GET" and path == "/v1/runs/run-sse-1":
            return httpx.Response(
                200,
                json={"run_id": "run-sse-1", "status": state["status"], "output": state["output"]},
            )
        return httpx.Response(404, json={"error": "not_found"})

    client = HermesRunsClient(
        "http://127.0.0.1:8642",
        "synthetic-bearer",
        transport=httpx.MockTransport(handler),
    )
    return client, calls, state


def test_sse_stream_reply_and_last_event_id_route(tmp_path):
    hermes, calls, _ = _streaming_hermes_client()
    store = ChatStore(tmp_path / "chat.sqlite3")
    service = ChatService(store, hermes, owner_id="alice", clock=lambda: 1000)
    auth = SyntheticAuth()
    req_id = str(uuid4())
    try:
        caps = hermes.capabilities()
        assert caps.run_events_sse is True
        assert caps.run_stop is True

        with TestClient(create_app(auth, service), base_url="http://127.0.0.1") as client:
            client.cookies.set(auth.cookie_name, "synthetic-cookie")
            assert client.get(f"/chat/messages/{req_id}/events").status_code == 404
            sent = client.post(
                "/chat/messages",
                headers={"Origin": "http://127.0.0.1", "X-Radhouse-CSRF": "synthetic-csrf"},
                json={"request_id": req_id, "text": "Stream hello"},
            )
            assert sent.status_code == 200
            bad_last_id = client.get(
                f"/chat/messages/{req_id}/events",
                headers={"Last-Event-ID": "not-a-number"},
            )
            assert bad_last_id.status_code == 422

            streamed = client.get(
                f"/chat/messages/{req_id}/events",
                headers={"Last-Event-ID": "0"},
            )
            assert streamed.status_code == 200
            assert streamed.headers["content-type"].startswith("text/event-stream")
            assert "id: 1\nevent: message.delta" in streamed.text
            assert '"delta":"Hello "' in streamed.text
            assert "id: 3\nevent: run.completed" in streamed.text
            assert '"output":"Hello world"' in streamed.text

            saved = store.find("alice", req_id)
            assert saved is not None
            assert saved["status"] == "completed"
            assert saved["output"] == "Hello world"
            event_calls = [c for c in calls if c[1] == "/v1/runs/run-sse-1/events"]
            assert len(event_calls) == 1
            assert event_calls[0][3].get("last-event-id") == "0"
    finally:
        hermes.close()


def test_sse_stream_terminates_cleanly_when_session_revoked_mid_stream(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="alice",
        username="alice",
        role="admin",
        password="synthetic-sse-reauth-password",
        totp_required=False,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="http://127.0.0.1",
        secure_cookie=False,
        clock=lambda: now,
    )
    hermes, _, _ = _streaming_hermes_client()
    store = ChatStore(tmp_path / "chat.sqlite3")
    service = ChatService(store, hermes, owner_id="alice", clock=lambda: 1000)
    req_id = str(uuid4())
    closed = {"value": False}
    seen_last_id = []

    def revoking_stream_reply(principal, request_id, *, last_event_id=None):
        seen_last_id.append(last_event_id)
        try:
            yield {"event": "message.delta", "request_id": request_id, "run_id": "run-sse-1", "seq": 1, "delta": "First "}
            # Revoke session in auth.sqlite3 mid-stream before yielding sensitive second delta.
            with sqlite3.connect(db_path) as conn:
                conn.execute("UPDATE sessions SET revoked_at = ? WHERE principal_id = ?", (now.timestamp(), principal))
            yield {"event": "message.delta", "request_id": request_id, "run_id": "run-sse-1", "seq": 2, "delta": "SECRET_AFTER_REVOKE"}
        finally:
            closed["value"] = True

    service.stream_reply = revoking_stream_reply
    try:
        with TestClient(create_app(auth, service), base_url="http://127.0.0.1") as client:
            login = client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1"},
                json={"username": "alice", "password": "synthetic-sse-reauth-password", "totp_code": ""},
            )
            assert login.status_code == 200
            csrf = login.json()["csrf_token"]
            assert client.post(
                "/chat/messages",
                headers={"Origin": "http://127.0.0.1", "X-Radhouse-CSRF": csrf},
                json={"request_id": req_id, "text": "Stream with mid-stream revoke"},
            ).status_code == 200

            resp = client.get(
                f"/chat/messages/{req_id}/events",
                headers={"Last-Event-ID": "7"},
            )
            assert resp.status_code == 200
            assert seen_last_id == [7]
            assert '"delta":"First "' in resp.text
            assert "SECRET_AFTER_REVOKE" not in resp.text
            assert 'event: run.error\ndata: {"event":"run.error","error":"authentication_required"}' in resp.text
            assert closed["value"] is True
    finally:
        hermes.close()


def test_stop_reply_route_cancels_active_run(tmp_path):
    hermes, _, state = _streaming_hermes_client()
    store = ChatStore(tmp_path / "chat.sqlite3")
    service = ChatService(store, hermes, owner_id="alice", clock=lambda: 1000)
    auth = SyntheticAuth()
    req_id = str(uuid4())
    try:
        with TestClient(create_app(auth, service), base_url="http://127.0.0.1") as client:
            client.cookies.set(auth.cookie_name, "synthetic-cookie")
            post_headers = {"Origin": "http://127.0.0.1", "X-Radhouse-CSRF": "synthetic-csrf"}
            assert client.post(f"/chat/messages/{req_id}/stop", headers=post_headers).status_code == 404
            assert client.post(
                "/chat/messages",
                headers=post_headers,
                json={"request_id": req_id, "text": "Stop this run"},
            ).status_code == 200
            stopped = client.post(
                f"/chat/messages/{req_id}/stop",
                headers=post_headers,
            )
            assert stopped.status_code == 200
            body = stopped.json()
            assert body["stopped_request_id"] == req_id
            assert body["status"] == "cancelled"
            assert state["stop_called"] is True
            saved = store.find("alice", req_id)
            assert saved["status"] == "cancelled"
            assert saved["output"] == "Partial answer"
    finally:
        hermes.close()


def test_browser_reset_route_works_idle_and_live(tmp_path):
    class ResettableNative(Native):
        def browser_session(self, session, operation, body):
            if operation == "reset":
                self.calls.append((session, operation, dict(body)))
                self.active = False
                return {
                    "session_id": session,
                    "state": "idle",
                    "generation": None,
                    "url": None,
                    "title": None,
                    "viewport": None,
                    "control": None,
                    "page_context": {"current": None, "previous": None},
                    "profile_reset": True,
                }
            return super().browser_session(session, operation, body)

    store = ChatStore(tmp_path / "chat.sqlite3")
    native = ResettableNative()
    auth = Auth()
    service = ChatService(store, object(), owner_id="alice", browser_enabled=True, browser_control=True)
    browser = BrowserSessionService(store, native, owner_id="alice", chat_service=service, clock=lambda: 1000)
    with TestClient(create_app(auth, service, browser=browser), base_url="http://127.0.0.1") as client:
        client.cookies.set(auth.cookie_name, "synthetic-cookie")
        store.record_browser_visit("alice", "https://example.org/history", 1000)
        # Idle reset with empty body clears local history and returns profile_reset: True.
        idle_reset = client.post("/chat/browser/reset", headers=HEADERS)
        assert idle_reset.status_code == 200
        idle_payload = idle_reset.json()
        assert idle_payload["state"] == "idle"
        assert idle_payload["profile_reset"] is True
        assert store.browser_preferences("alice")["history"] == []

        # Open a live browser, then reset with explicit binding payload.
        assert client.post("/chat/browser/open", headers=HEADERS).status_code == 200
        store.record_browser_visit("alice", "https://example.org/live", 1001)
        live_reset = client.post("/chat/browser/reset", headers=HEADERS, json=CONTROL)
        assert live_reset.status_code == 200
        live_payload = live_reset.json()
        assert live_payload["state"] == "idle"
        assert live_payload["profile_reset"] is True
        assert store.browser_preferences("alice")["history"] == []
        assert any(op == "reset" for _, op, _ in native.calls)


def test_main_app_factory_wires_sidecar_endpoint_and_sqlite_auth(tmp_path, monkeypatch):
    auth_db = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    provision_local_user(
        auth_db,
        encryption_key=key,
        principal_id="owner",
        username="owner",
        role="admin",
        password="synthetic-owner-passphrase-1234",
        totp_required=False,
    )
    config_path = tmp_path / "chat.json"
    config_path.write_text(
        json.dumps(
            {
                "auth_db_path": str(auth_db),
                "auth_encryption_key": key,
                "origin": "http://127.0.0.1:8090",
                "owner_id": "owner",
                "hermes_endpoint": "http://hermes-v1:8642",
                "hermes_bearer": "synthetic-hermes-token",
                "sidecar_endpoint": "http://radhouse-sidecar:8643",
                "sidecar_bearer": "synthetic-sidecar-token",
                "transcript_path": str(tmp_path / "chat.sqlite3"),
                "secure_cookie": False,
                "browser_enabled": True,
                "browser_streaming_enabled": True,
                "document_access_enabled": True,
            }
        ),
        encoding="utf-8",
    )
    config_path.chmod(0o600)
    monkeypatch.setenv("RADHOUSE_CHAT_CONFIG", str(config_path))
    monkeypatch.setenv("RADHOUSE_ALLOW_INTERNAL_HTTP", "1")

    app = app_factory()
    with TestClient(app, base_url="http://127.0.0.1:8090") as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/manifest.webmanifest").status_code == 200
