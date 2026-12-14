"""Small chat boundary and recovery proof with synthetic Hermes transport."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from radhouse.auth.local import LocalSession
from radhouse.chat.app import create_app
from radhouse.chat.service import ChatService
from radhouse.chat.store import ChatStore
from radhouse.chat.types import Rejected
from radhouse.integrations.hermes import HermesRunsClient


class SyntheticHermes:
    def __init__(self):
        self.requests = []
        self.runs = {}
        self.lose_ack = False
        self.disable_tools = True
        self.status = "running"
        self.output = "A synthetic reply."
        self.offline = False
        self.retention_seconds = 3600
        self.client = HermesRunsClient("http://127.0.0.1", "synthetic-only", transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        if self.offline:
            raise httpx.ConnectError("synthetic failure", request=request)
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={"features": {"runs_idempotency": {"supported": True, "durable": True, "retention_seconds": self.retention_seconds}, "runs_disable_tools": {"supported": self.disable_tools}}})
        if request.method == "POST":
            body = json.loads(request.content)
            key = request.headers["Idempotency-Key"]
            self.requests.append((key, body))
            replayed = key in self.runs
            run_id = self.runs.setdefault(key, "run_" + uuid4().hex)
            if self.lose_ack:
                self.lose_ack = False
                raise httpx.ReadError("synthetic lost acknowledgement", request=request)
            return httpx.Response(202, headers={"Idempotency-Replayed": "true" if replayed else "false"}, json={"run_id": run_id, "status": self.status if replayed else "started", "replayed": replayed})
        run_id = request.url.path.split("/")[-1]
        return httpx.Response(200, json={"run_id": run_id, "status": self.status, "output": self.output if self.status in {"completed", "failed"} else None})


class SyntheticAuth:
    cookie_name = "radhouse_session"
    secure_cookie = False

    def __init__(self):
        self.principal = "alice"
        self.active = True

    def health(self):
        pass

    def verify_origin(self, request):
        if request.headers.get("origin") != "http://127.0.0.1":
            raise Rejected("request_origin_denied", 403)

    def login(self, username, password, totp_code, source, *, remember_browser):
        if (username, password, totp_code) != ("alice", "synthetic-password", "123456"):
            raise Rejected("login_denied", 401)
        self.active = True
        return LocalSession("synthetic-cookie", "synthetic-csrf", self.principal, "alice", datetime.now(timezone.utc), "personal-alice:alice:radhouse", 1, "personal-alice")

    def session(self, request):
        if not self.active or request.cookies.get(self.cookie_name) != "synthetic-cookie":
            raise Rejected("authentication_required", 401)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            self.verify_origin(request)
            if request.headers.get("x-radhouse-csrf") != "synthetic-csrf":
                raise Rejected("csrf_denied", 403)
        return LocalSession("synthetic-cookie", "synthetic-csrf", self.principal, "alice", datetime.now(timezone.utc), "personal-alice:alice:radhouse", 1, "personal-alice")

    refresh = session

    def revoke(self, request):
        self.session(request)
        self.active = False


@pytest.fixture
def chat(tmp_path):
    hermes = SyntheticHermes()
    store = ChatStore(tmp_path / "chat.sqlite3")
    service = ChatService(store, hermes.client, owner_id="alice", clock=lambda: 1000)
    yield service, hermes
    hermes.client.close()


def test_restart_keeps_session_transcript_and_run_without_redispatch(chat):
    service, hermes = chat
    request_id = str(uuid4())
    service.send("alice", request_id, "Hello")
    assert service.poll("alice")["turns"][0]["status"] == "running"
    reopened = ChatService(ChatStore(service.store.path), hermes.client, owner_id="alice", clock=lambda: 1001)
    hermes.status = "completed"
    assert reopened.poll("alice")["turns"][0]["output"] == "A synthetic reply."
    reopened.send("alice", request_id, "Hello")
    assert len(hermes.requests) == 1
    reopened.send("alice", str(uuid4()), "Continue")
    assert hermes.requests[0][1]["session_id"] == hermes.requests[1][1]["session_id"]
    assert all(body["disable_tools"] is True for _, body in hermes.requests)


def test_lost_ack_retries_saved_key_and_reads_completed_replay(chat):
    service, hermes = chat
    key = str(uuid4())
    hermes.lose_ack = True
    with pytest.raises(Rejected, match="assistant_unavailable"):
        service.send("alice", key, "Keep this")
    assert service.store.pending("alice")["error"] == "reply_dispatch_uncertain"
    hermes.status = "completed"
    reopened = ChatService(ChatStore(service.store.path), hermes.client, owner_id="alice", clock=lambda: 1001)
    reopened.send("alice", key, "Keep this")
    assert hermes.requests[0] == hermes.requests[1]
    assert len(hermes.runs) == 1
    assert reopened.poll("alice")["turns"][0]["output"] == "A synthetic reply."


def test_old_retry_acknowledges_exact_request_outside_latest_history_page(chat):
    service, hermes = chat
    hermes.status = "completed"
    first = str(uuid4())
    service.send("alice", first, "Keep this older message")
    service.poll("alice")
    for index in range(50):
        service.send("alice", str(uuid4()), f"A later message {index}")
        service.poll("alice")
    response = service.retry("alice", first)
    assert response["accepted_request_id"] == first
    assert len(response["turns"]) == 50
    assert all(turn["request_id"] != first for turn in response["turns"])
    assert len(hermes.runs) == 51
    auth = SyntheticAuth()
    with TestClient(create_app(auth, service), base_url="http://127.0.0.1") as client:
        path = f"/chat/messages/{first}"
        assert client.get(path).status_code == 401
        client.cookies.set(auth.cookie_name, "synthetic-cookie")
        receipt = client.get(path).json()["turn"]
        assert receipt['request_id'] == first
        assert receipt['status'] == 'completed'
        assert receipt["output"] == "A synthetic reply."
        assert client.get(f"/chat/messages/{uuid4()}").status_code == 404
        auth.principal = "bob"
        assert client.get(path).status_code == 403
    assert len(hermes.requests) == 51


def test_never_attempted_reservation_can_prepare_after_restart(chat):
    service, hermes = chat
    request_id = str(uuid4())
    service.store.reserve("alice", request_id, "Still unsent", 1000)
    reopened = ChatService(ChatStore(service.store.path), hermes.client, owner_id="alice", clock=lambda: 6000)
    reopened.retry("alice", request_id)
    receipt = reopened.store.find("alice", request_id)
    assert receipt["created_at"] == 1000
    assert receipt['first_dispatch_at'] == 6000
    assert receipt['retry_until'] == 9540
    assert len(hermes.requests) == 1


@pytest.mark.parametrize("now,expired", [(1001, False), (4000, True)])
def test_schema_three_unknown_submission_keeps_conservative_deadline(chat, now, expired):
    service, hermes = chat
    request_id = str(uuid4())
    service.store.reserve("alice", request_id, "Legacy uncertain submission", 1000)
    with sqlite3.connect(service.store.path) as db:
        db.execute("ALTER TABLE turns DROP COLUMN first_dispatch_at")
        db.execute("UPDATE turns SET retry_until=4000")
    reopened = ChatService(ChatStore(service.store.path), hermes.client, owner_id="alice", clock=lambda: now)
    if expired:
        with pytest.raises(Rejected, match="reply_recovery_required"): reopened.retry("alice", request_id)
    else:
        reopened.retry("alice", request_id)
    receipt = reopened.store.find("alice", request_id)
    assert receipt['first_dispatch_at'] == 1000
    assert receipt['retry_until'] == 4000
    with reopened.store.connection() as db: assert db.execute("PRAGMA user_version").fetchone()[0] == 3
    assert len(hermes.requests) == (0 if expired else 1)


def test_expired_unknown_dispatch_never_sends_again(chat):
    service, hermes = chat
    key = str(uuid4()); hermes.lose_ack = True
    with pytest.raises(Rejected): service.send("alice", key, "Uncertain")
    service.clock = lambda: 4540
    with pytest.raises(Rejected, match="reply_recovery_required"):
        service.send("alice", key, "Uncertain")
    response = service.send("alice", str(uuid4()), "Another")
    assert response["turns"][-1]["status"] == "waiting"
    service.poll("alice")
    assert len(hermes.requests) == 1


def test_conflicting_replay_is_refused_and_second_message_waits(chat):
    service, hermes = chat
    key = str(uuid4()); service.send("alice", key, "Original")
    with pytest.raises(Rejected, match="message_conflict"): service.send("alice", key, "Changed")
    assert service.send("alice", str(uuid4()), "Second")["turns"][-1]["status"] == "waiting"
    assert len(hermes.requests) == 1


def test_concurrent_messages_reserve_only_one_active_turn(chat):
    service, hermes = chat
    def send(_):
        try: service.send("alice", str(uuid4()), "Concurrent")
        except Rejected as error: return error.code
        return "accepted"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, range(2)))
    assert sorted(results) == ["accepted", "accepted"]
    assert len(hermes.runs) == 1


def test_tools_capability_missing_or_offline_never_dispatches(chat):
    service, hermes = chat
    hermes.disable_tools = False
    with pytest.raises(Rejected, match="chat_capability_unavailable"):
        service.send("alice", str(uuid4()), "Hello")
    hermes.offline = True
    with pytest.raises(Rejected, match="assistant_unavailable"):
        service.send("alice", str(uuid4()), "Hello")
    assert service.store.history("alice")["turns"] == []
    assert hermes.requests == []


@pytest.mark.parametrize("state,output,error", [("completed", " ", "empty_reply"), ("failed", None, "reply_failed"), ("interrupted", None, "reply_interrupted")])
def test_terminal_failure_is_honest_and_allows_next_turn(chat, state, output, error):
    service, hermes = chat
    service.send("alice", str(uuid4()), "Question")
    hermes.status, hermes.output = state, output
    turn = service.poll("alice")["turns"][0]
    assert turn['error'] == error
    assert turn['output'] is None
    assert service.store.pending("alice") is None


@pytest.mark.parametrize("output,retained",[("A useful partial finding.",True),("  ",False),(None,False)])
def test_failed_partial_reply_is_retained_without_claiming_completion(chat,output,retained):
    service,hermes=chat
    request_id=str(uuid4());service.send("alice",request_id,"Question")
    hermes.status,hermes.output="failed",output
    turn=service.poll("alice")["turns"][0]
    assert turn["status"]=="failed" and turn["error"]=="reply_failed"
    assert turn["output"]==(output if retained else None)
    assert service.store.pending("alice") is None
    restarted=ChatStore(service.store.path).history("alice")["turns"][0]
    assert restarted["status"]=="failed" and restarted["output"]==turn["output"]
    assert len(hermes.requests)==1


def test_status_outage_keeps_saved_run_for_later_observation(chat):
    service, hermes = chat
    service.send("alice", str(uuid4()), "Question")
    hermes.offline = True
    with pytest.raises(Rejected, match="assistant_unavailable"): service.poll("alice")
    assert service.store.pending("alice")["error"] == "reply_status_unavailable"
    hermes.offline = False; hermes.status = "completed"
    assert service.poll("alice")["turns"][0]["output"]
    assert len(hermes.requests) == 1


def test_stale_observation_cannot_regress_completed_response(chat):
    service, hermes = chat
    service.send("alice", str(uuid4()), "Question")
    pending = service.store.pending("alice")
    hermes.status = "completed"; service.poll("alice")
    service.store.observe(pending, "running")
    assert service.store.history("alice")["turns"][0]["status"] == "completed"


def test_owner_is_server_bound_and_history_is_paged(chat):
    service, _hermes = chat
    with pytest.raises(Rejected, match="owner_access_required"): service.send("bob", str(uuid4()), "Secret")
    for i in range(55):
        turn = service.store.reserve("alice", str(uuid4()), str(i), 1000)
        service.store.attach(turn, "run_" + str(i), "running")
        service.store.observe(service.store.pending("alice"), "completed", output="reply")
    latest = service.store.history("alice")
    assert len(latest['turns']) == 50
    assert latest['turns'][0]['text'] == '5'
    earlier = service.store.history("alice", latest["older_before"])
    assert [t["text"] for t in earlier["turns"]] == [str(i) for i in range(5)]
    assert earlier["older_before"] is None
    assert service.store.history("bob")["turns"] == []


def test_authentication_origin_csrf_and_public_contract(chat):
    service, hermes = chat; auth = SyntheticAuth()
    with TestClient(create_app(auth, service), base_url="http://127.0.0.1") as client:
        assert client.get("/chat/history").status_code == 401
        login = {"username": "alice", "password": "synthetic-password", "totp_code": "123456"}
        assert client.post("/auth/login", json=login).status_code == 403
        response = client.post("/auth/login", json=login, headers={"Origin": "http://127.0.0.1"})
        assert response.status_code == 200
        assert 'HttpOnly' in response.headers['set-cookie']
        assert response.headers["cache-control"] == "no-store"
        headers = {"Origin": "http://127.0.0.1", "X-Radhouse-CSRF": response.json()["csrf_token"]}
        body = {"request_id": str(uuid4()), "text": "Hello"}
        assert client.post("/chat/messages", json=body).status_code == 403
        assert client.post("/chat/messages", json=body, headers={**headers, "Origin": "https://evil.test"}).status_code == 403
        invalid = client.post("/chat/messages", json={**body, "session_id": "chosen"}, headers=headers)
        assert invalid.status_code == 422
        assert 'Hello' not in invalid.text
        assert client.post("/chat/messages", json=body, headers=headers).status_code == 200
        assert "session_id" not in client.get("/chat/history").text
        auth.principal = "bob"
        assert client.get("/chat/history").status_code == 403
        assert client.get("/chat/reply").status_code == 403
        auth.principal = "alice"
        assert client.post("/auth/logout", json={}, headers=headers).status_code == 204
        assert client.get("/chat/history").status_code == 401
    assert len(hermes.requests) == 1


def test_store_refuses_public_file_and_foreign_schema(tmp_path):
    path = tmp_path / "public.sqlite3"; path.touch(mode=0o644)
    with pytest.raises(ValueError, match="private_regular_file"): ChatStore(path)
    path.chmod(0o600)
    import sqlite3
    with sqlite3.connect(path) as db: db.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="chat_schema_mismatch"): ChatStore(path)


def test_web_process_saves_reply_while_browser_is_closed(chat):
    import time
    service, hermes = chat
    with TestClient(create_app(SyntheticAuth(), service)):
        service.send("alice", str(uuid4()), "Finish while I am away")
        hermes.status = "completed"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if service.store.history("alice")["turns"][0]["output"]:
                break
            time.sleep(0.05)
        assert service.store.history("alice")["turns"][0]["output"] == "A synthetic reply."
    assert len(hermes.runs) == 1


def test_prepare_moves_scaffolding_to_ephemeral_instructions_and_keeps_input_clean(chat):
    service, hermes = chat
    context = ["Standing responsibility active."]
    service.responsibility_context = lambda: context[0]
    req_id = str(uuid4())
    hermes.lose_ack = True
    with pytest.raises(Rejected, match="assistant_unavailable"):
        service.send("alice", req_id, "What is on my plate?")
    context[0] = "Changed responsibility."
    service.retry("alice", req_id)
    first_body, retry_body = hermes.requests[0][1], hermes.requests[1][1]
    assert first_body["input"] == "What is on my plate?"
    assert retry_body["input"] == "What is on my plate?"
    assert first_body["instructions"] == "Standing responsibility active."
    assert retry_body["instructions"] == "Standing responsibility active."


def test_chat_service_stop_halts_active_run_and_cancels_waiting_followup(tmp_path):
    stopped_runs = []

    def handler(request):
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={
                "features": {
                    "runs_idempotency": {"supported": True, "durable": True, "retention_seconds": 3600},
                    "runs_disable_tools": {"supported": True},
                    "run_stop": True,
                }
            })
        if request.method == "POST" and request.url.path == "/v1/runs":
            return httpx.Response(
                202,
                headers={"Idempotency-Replayed": "false"},
                json={"run_id": "run_stop_1", "status": "started", "replayed": False},
            )
        if request.method == "POST" and request.url.path == "/v1/runs/run_stop_1/stop":
            stopped_runs.append("run_stop_1")
            return httpx.Response(200, json={"run_id": "run_stop_1", "status": "stopping"})
        return httpx.Response(200, json={"run_id": "run_stop_1", "status": "cancelled"})

    with HermesRunsClient("http://127.0.0.1:8642", "synthetic", transport=httpx.MockTransport(handler)) as client:
        service = ChatService(ChatStore(tmp_path / "chat.sqlite3"), client, owner_id="alice", clock=lambda: 1000)
        first = str(uuid4())
        second = str(uuid4())
        service.send("alice", first, "First turn")
        service.send("alice", second, "Queued turn")

        # Stopping the queued follow-up cancels it locally without calling Hermes.
        waiting_stop = service.stop("alice", second)
        assert waiting_stop["status"] == "cancelled"
        assert stopped_runs == []

        # Stopping the active run calls POST /v1/runs/{run_id}/stop.
        active_stop = service.stop("alice", first)
        assert active_stop["status"] == "stopping"
        assert active_stop["stopped_request_id"] == first
        assert stopped_runs == ["run_stop_1"]

        # Poll observes terminal cancelled state.
        service.poll("alice")
        assert service.store.find("alice", first)["status"] == "cancelled"
        # Repeating stop on a terminal turn is idempotent.
        again = service.stop("alice", first)
        assert again["status"] == "cancelled"
        assert stopped_runs == ["run_stop_1"]


def test_chat_service_stream_reply_streams_deltas_persists_output_and_advances_queue(tmp_path):
    dispatches = []

    def handler(request):
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={
                "features": {
                    "runs_idempotency": {"supported": True, "durable": True, "retention_seconds": 3600},
                    "runs_disable_tools": {"supported": True},
                    "run_events_sse": True,
                }
            })
        if request.method == "POST" and request.url.path == "/v1/runs":
            idx = len(dispatches) + 1
            dispatches.append(json.loads(request.content))
            return httpx.Response(
                202,
                headers={"Idempotency-Replayed": "false"},
                json={"run_id": f"run_stream_{idx}", "status": "started", "replayed": False},
            )
        if request.url.path == "/v1/runs/run_stream_1/events":
            sse = (
                ": open\n\n"
                'id: 1\ndata: {"event":"message.delta","run_id":"run_stream_1","seq":1,"delta":"Streamed "}\n\n'
                'id: 2\ndata: {"event":"message.delta","run_id":"run_stream_1","seq":2,"delta":"reply."}\n\n'
                'id: 3\ndata: {"event":"run.completed","run_id":"run_stream_1","seq":3,"output":"Streamed reply."}\n\n'
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    with HermesRunsClient("http://127.0.0.1:8642", "synthetic", transport=httpx.MockTransport(handler)) as client:
        service = ChatService(ChatStore(tmp_path / "chat.sqlite3"), client, owner_id="alice", clock=lambda: 1000)
        first = str(uuid4())
        second = str(uuid4())
        service.send("alice", first, "First")
        service.send("alice", second, "Second")

        events = list(service.stream_reply("alice", first))
        assert [e["event"] for e in events] == ["message.delta", "message.delta", "run.completed"]
        assert events[-1]["output"] == "Streamed reply."
        assert service.store.find("alice", first)["status"] == "completed"
        assert service.store.find("alice", first)["output"] == "Streamed reply."
        # Queued follow-up automatically dispatched after stream completed!
        assert len(dispatches) == 2
        assert dispatches[1]["input"] == "Second"
        # Streaming an already terminal turn returns its saved terminal event immediately.
        terminal = list(service.stream_reply("alice", first))
        assert terminal == [{
            "event": "run.completed",
            "request_id": first,
            "run_id": "run_stream_1",
            "status": "completed",
            "output": "Streamed reply.",
            "error": None,
        }]


def test_live_preview_filters_duplicate_sequences_and_keeps_tool_data_private(chat, monkeypatch):
    from radhouse.integrations.hermes import HermesRunEvent

    service, hermes = chat
    request_id = str(uuid4())
    service.send("alice", request_id, "Which cabin?")
    run_id = service.store.find("alice", request_id)["run_id"]
    events = [
        HermesRunEvent("message.interim", run_id, 1, text="Comparing prices", data={"already_streamed": True}),
        HermesRunEvent("tool.started", run_id, 2, data={"preview": "PRIVATE TOOL"}),
        HermesRunEvent("reasoning.available", run_id, 3, text="PRIVATE REASONING"),
        HermesRunEvent("message.delta", run_id, 4, delta="Birch"),
        HermesRunEvent("message.delta", run_id, 4, delta="duplicate"),
        HermesRunEvent("message.delta", run_id, 5, delta=" 🌲"),
        HermesRunEvent("run.completed", run_id, 6, status="completed"),
    ]
    monkeypatch.setattr(hermes.client, "stream_events", lambda *a, **kw: iter(events))
    observed = list(service.stream_reply("alice", request_id))
    assert observed[0]["already_streamed"] is True
    assert "PRIVATE" not in json.dumps(observed)
    assert [e["seq"] for e in observed] == [1, 2, 3, 4, 5, 6]
    assert service.store.find("alice", request_id)["output"] == "Birch 🌲"
    assert len(hermes.requests) == 1


@pytest.mark.parametrize("last_event_id", [None, 0])
def test_incomplete_replay_cannot_persist_only_the_visible_suffix(chat, monkeypatch, last_event_id):
    from radhouse.integrations.hermes import HermesRunEvent

    service, hermes = chat
    request_id = str(uuid4())
    service.send("alice", request_id, "First")
    run_id = service.store.find("alice", request_id)["run_id"]
    hermes.status = "completed"
    hermes.output = "The complete answer."
    first = 8 if last_event_id is None else last_event_id + 1
    events = [
        HermesRunEvent("message.delta", run_id, first, delta="answer."),
        HermesRunEvent("run.completed", run_id, first + 1, status="completed"),
    ]
    if last_event_id is None:
        events.insert(0, HermesRunEvent("replay.truncated", run_id))
    monkeypatch.setattr(hermes.client, "stream_events", lambda *a, **kw: iter(events))
    stream = service.stream_reply("alice", request_id, last_event_id=last_event_id)
    assert list(stream)[-1]["output"] == hermes.output
    assert service.store.find("alice", request_id)["output"] == hermes.output
