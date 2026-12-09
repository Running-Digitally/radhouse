"""Session integration with exact upstream handlers and one real disposable Unix ACK channel."""

import asyncio
import hashlib
import json
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, Optional
from uuid import uuid4

import pytest

from tests.test_browser_control import control
from tests.test_hermes_runtime_bridge import (
    RUNTIME,
    Response,
    bridge,
    request,
)
from tests.test_native_control import Executor, native, success


@pytest.fixture
def session(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "radhouse_browser_control", control)
    monkeypatch.setitem(sys.modules, "radhouse_native_control", native)
    aiohttp = ModuleType("aiohttp")
    aiohttp.web = SimpleNamespace(json_response=Response)
    monkeypatch.setitem(sys.modules, "aiohttp", aiohttp)
    c = control.BrowserController(
        tmp_path / "browser.sqlite3", maintenance_held=lambda: False
    )
    monkeypatch.setattr(bridge, "_controller", c)
    monkeypatch.setattr(bridge, "_vault", None)
    monkeypatch.setattr(bridge, "_owned_browsers", {})
    monkeypatch.setattr(bridge, "_relays", {})
    monkeypatch.setattr(bridge, "_browser_configuration", {"qualified": True})
    monkeypatch.setattr(bridge, "maintenance_held", lambda: False)
    monkeypatch.setattr(bridge, "_callback", object())
    monkeypatch.setattr(bridge, "_redacted", lambda value: value)
    browser = ModuleType("tools.browser_tool")
    tools = ModuleType("tools")
    browser._cloud = SimpleNamespace(_is_local_mode=lambda: True)
    browser._cleanup_lock = threading.RLock()
    browser._active_sessions = {}
    tools.browser_tool = browser
    lifecycle = ModuleType("tools.browser_tool_lifecycle")
    touches = []
    released = []
    lifecycle._update_session_activity = lambda sid: touches.append(sid)
    lifecycle._release_session_resources = lambda sid, record: released.append(sid)
    tools.browser_tool_lifecycle = lifecycle
    for module in (tools, browser, lifecycle):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    owner = control.OwnerBinding("alice", "a" * 64, 1, "tab-1")
    identity = control.BrowserIdentity("conversation", "session", "generation-1")
    run = control.RunBinding("old-run", "session", "old-dispatch")

    def respond(command):
        data = {"connected": True}
        if command["action"] == "evaluate":
            script = command["script"]
            data = {
                "result": False
                if script.startswith("Array.from")
                else (
                    "https://fixture.invalid"
                    if script == "location.origin"
                    else {
                        "url": "https://fixture.invalid/page?secret=omitted",
                        "title": "Fixture",
                        "width": 1280,
                        "height": 720,
                    }
                )
            }
        elif command["action"] == "navigate":
            data = {"url": command["url"], "title": "Fixture"}
        elif command["action"] == "back":
            data = {"url": "https://fixture.invalid/previous"}
        elif command["action"] == "snapshot":
            data = {"snapshot": "textbox [ref=e1]", "refs": {"e1": {"role": "textbox"}}}
        return success(command, data)

    executor = Executor(respond)
    owned = bridge.OwnedBrowser(identity, {}, 1234, 123.0, executor.connect())
    monkeypatch.setattr(bridge, "_pid_gone", lambda pid, started: False)
    monkeypatch.setattr(
        bridge,
        "_session_stream",
        lambda sid: (
            (23000, identity.generation) if sid in bridge._owned_browsers else None
        ),
    )

    def bind(run=run):
        c.bind_browser(
            identity,
            run,
            owner.principal_id,
            native_name="h_0123456789",
            native_pid=1234,
            native_started=123.0,
        )
        bridge._owned_browsers["session"] = owned
        return c.state(identity)

    def human():
        state = c.state(identity)
        state = c.request_takeover(
            identity,
            owner,
            "take-1",
            revision=state.revision,
            auth_expires_at=time.time() + 600,
        )
        return bridge._fence_takeover(owned, state)

    def body(state=None):
        state = state or c.state(identity)
        return {
            "owner": {
                "principal_id": owner.principal_id,
                "conversation_id": identity.conversation_id,
                "auth_session_digest": owner.auth_session_digest,
                "binding_revision": owner.binding_revision,
                "tab_id": owner.tab_id,
            },
            "auth_expires_at": time.time() + 600,
            "generation": identity.generation,
            "revision": state.revision,
            "lease_id": state.lease.lease_id if state.lease else None,
        }

    async def frame(*args, **kw):
        return {
            "url": "https://fixture.invalid/page",
            "jpeg": "jpeg",
            "frame_id": "frame-1",
            "received_at": time.time(),
            "captured_at": time.time(),
        }

    monkeypatch.setattr(bridge, "_native_frame", frame)
    value = SimpleNamespace(
        _check_auth=lambda req: None,
        _run_statuses={"old-run": {"session_id": "session", "status": "completed"}},
        _run_idempotency_scope=lambda req: "owner",
    )

    def call(operation, body=None):
        payload = body or {
            "owner": {
                "principal_id": "alice",
                "conversation_id": "conversation",
                "auth_session_digest": "a" * 64,
                "binding_revision": 1,
                "tab_id": "tab-1",
            },
            "auth_expires_at": time.time() + 600,
        }
        req = request(payload)
        req.match_info = {"session_id": "session"}
        req.path = "/v1/browser-sessions/session/" + operation

        async def invoke():
            response = await bridge.handle_browser_session(
                value, req, operation=operation, api_server=None
            )
            return response.status, json.loads(response.body)

        return asyncio.run(invoke())

    fixture = SimpleNamespace(
        c=c,
        owner=owner,
        identity=identity,
        run=run,
        owned=owned,
        executor=executor,
        browser=browser,
        lifecycle=lifecycle,
        touches=touches,
        released=released,
        bind=bind,
        human=human,
        body=body,
        value=value,
        call=call,
    )
    yield fixture
    executor.close()


TOOL_ARGUMENTS = [
    ("browser_navigate", {"url": "https://fixture.invalid/page"}),
    ("browser_snapshot", {}),
    ("browser_click", {"ref": "e1"}),
    ("browser_type", {"ref": "e1", "text": "disposable"}),
    ("browser_scroll", {"direction": "down"}),
    ("browser_back", {}),
    ("browser_press", {"key": "Enter"}),
]


@pytest.mark.parametrize("name,args", TOOL_ARGUMENTS)
def test_seven_sidecar_browser_tools_share_gate_and_unix_transport(
    session, monkeypatch, name, args
):
    session.bind()
    token = bridge.bind_run_context(
        session.run.run_id,
        "session",
        session.run.dispatch_key,
        None,
        {"principal_id": "alice", "conversation_id": "conversation"},
    )
    monkeypatch.setattr(bridge, "_launch_owned", lambda *a, **kw: session.owned)
    try:
        result = json.loads(bridge.execute_browser_tool(name, args, task_id="session"))
        assert result["success"] is True
        assert session.executor.requests
        session.human()
        count = len(session.executor.requests)
        assert json.loads(bridge.execute_browser_tool(name, args, task_id="session")) == {
            "error": "browser_access_unavailable"
        }
        assert len(session.executor.requests) == count
    finally:
        bridge.reset_run_context(token)


def test_private_mode_suppresses_previous_page_and_handback_scrubs_private_history(session):
    session.bind()
    status_agent, payload_agent = session.call("status")
    assert status_agent == 200
    assert payload_agent["page_context"]["current"]["url"] == "https://fixture.invalid/page"

    state = session.human()
    assert state.mode == "human"
    assert bridge.suppress_private_page_observation(state) is True
    session.owned.current_page = {"url": "https://private.invalid/login", "title": "Private Login"}
    status_priv, payload_priv = session.call("status")
    assert status_priv == 200
    # Private-mode metadata refresh must NEVER roll the private URL into previous_page or controller history.
    assert session.owned.previous_page is None
    assert payload_priv["page_context"]["previous"] is None
    assert session.c.state(session.identity).previous_page is None
    assert session.c.state(session.identity).current_page == {
        "url": "https://fixture.invalid/page",
        "title": "Fixture",
    }

    session.owned.previous_page = {"url": "https://private.invalid/bank", "title": "Private"}
    bridge.scrub_private_handback(session.owned)
    assert session.owned.previous_page is None
    assert session.owned.current_page is None
    assert session.c.state(session.identity).current_page is None
    assert session.c.state(session.identity).previous_page is None


def test_browser_reset_operation_closes_live_browser_resets_profile_and_preserves_vault(session, monkeypatch):
    session.bind()
    reset_calls = []

    class FakeRemote:
        async def call(self, op, **kwargs):
            reset_calls.append((op, kwargs))
            return {"reset": True} if op == "reset_profile" else {"downloads": []}

    class FakeRuntime:
        remote = FakeRemote()
        async def stop(self):
            reset_calls.append(("stop", {}))

    class FakeStreaming:
        runtime = FakeRuntime()
        async def ensure(self, br, owned):
            return self.runtime
        def retire(self):
            reset_calls.append(("retire", {}))

    def gone(pid, started):
        return bool(
            session.executor.requests
            and session.executor.requests[-1]["action"] == "close"
        )

    monkeypatch.setattr(bridge, "_streaming", FakeStreaming())
    monkeypatch.setattr(bridge, "_pid_gone", gone)
    session.c.reserve_agent(session.identity, session.run, "cmd-1")
    session.c.complete_agent(session.identity, session.run, "cmd-1", outcome="completed")
    session.value._run_statuses["old-run"] = {"session_id": "session", "status": "completed"}

    status_code, payload = session.call("reset", session.body())
    assert status_code == 200
    assert payload["state"] == "idle"
    assert payload["profile_reset"] is True
    assert payload["page_context"] == {"current": None, "previous": None}
    assert any(req["action"] == "close" for req in session.executor.requests)
    assert any(op == "reset_profile" for op, _ in reset_calls)
    assert any(op == "stop" for op, _ in reset_calls)

    reset_calls.clear()
    status_idle, payload_idle = session.call("reset")
    assert status_idle == 200
    assert payload_idle["state"] == "idle"
    assert payload_idle["profile_reset"] is True
    assert any(op == "reset_profile" for op, _ in reset_calls)


def test_status_and_frame_before_chat_are_passive_and_open_is_explicit(
    session, monkeypatch
):
    count = []

    def launch(*a, **kw):
        count.append(kw)
        session.bind(None)
        return session.owned

    monkeypatch.setattr(bridge, "_launch_owned", launch)
    status, response = session.call("status")
    assert status == 200 and response["state"] == "idle" and not count
    payload = {
        "session_id": "session",
        "owner": {
            "principal_id": "alice",
            "conversation_id": "conversation",
            "auth_session_digest": "a" * 64,
            "binding_revision": 1,
            "tab_id": "tab-1",
        },
        "auth_expires_at": time.time() + 600,
    }
    status, response = session.call("open", payload)
    assert status == 200 and response["control"]["mode"] == "human"
    assert count == [{}] and session.c.state(session.identity).admitted_run is None
    # Opening a browser enters Private human mode: metadata is suppressed and submit_metadata is not run.
    assert response["url"] is None
    assert response["title"] is None
    assert response["page_context"] == {"current": None, "previous": None}
    assert (
        len(session.executor.requests) == 1
    )  # same-channel fence only; Private mode never queries page metadata.


def test_agent_presence_renews_native_idle_without_takeover(session):
    session.bind()
    old = session.c.state(session.identity)
    status, response = session.call("heartbeat", session.body(old))
    assert status == 200 and response["control"]["mode"] == "agent"
    assert response["control"]["revision"] == old.revision
    assert "lease_id" not in response["control"] and session.touches == ["session"]
    assert session.executor.requests[0]["action"] == "stream_status"


def test_quiescent_close_preserves_previous_metadata_without_reopening(
    session, monkeypatch
):
    session.bind()
    session.owned.metadata()

    def gone(pid, started):
        return bool(
            session.executor.requests
            and session.executor.requests[-1]["action"] == "close"
        )

    monkeypatch.setattr(bridge, "_pid_gone", gone)
    status, response = session.call("close", session.body())
    assert status == 200 and response["state"] == "idle"
    assert response["page_context"] == {
        "current": None,
        "previous": {"url": "https://fixture.invalid/page", "title": "Fixture"},
    }
    assert session.released == ["session"]
    count = len(session.executor.requests)
    status, again = session.call("status")
    assert (
        again["page_context"] == response["page_context"]
        and len(session.executor.requests) == count
    )


def test_close_cannot_interrupt_an_active_agent_or_nonterminal_reply(session):
    session.bind()
    session.value._run_statuses["old-run"]["status"] = "running"
    assert session.call("close", session.body())[0] == 409
    assert not session.executor.requests
    session.value._run_statuses["old-run"]["status"] = "completed"
    session.c.reserve_agent(session.identity, session.run, "busy")
    assert session.call("close", session.body())[0] == 409
    assert not session.executor.requests


def test_human_input_applied_retry_keeps_saved_ack_after_frame_changes(session):
    session.bind()
    state = session.human()
    session.owned.viewport = {"width": 1280, "height": 720}
    relay = bridge.NativeRelay.__new__(bridge.NativeRelay)
    relay.generation = "generation-1"
    relay.frame = {"frame_id": "f1", "received_at": time.time()}
    relay.recent_frames = bridge.deque([("f1", relay.frame["received_at"])], maxlen=256)
    bridge._relays["session"] = relay
    body = {
        **session.body(state),
        "sequence": 1,
        "frame_id": "f1",
        "viewport": session.owned.viewport,
        "operation": "click",
        "arguments": {"x": 20, "y": 30},
    }
    first = bridge._human_input(session.owned, session.owner, body)
    bridge._relays["session"].frame = {"frame_id": "f2", "received_at": time.time()}
    count = len(session.executor.requests)
    assert bridge._human_input(session.owned, session.owner, body) == first
    assert (
        first == {"success": True, "outcome": "applied", "sequence": 1}
        and len(session.executor.requests) == count
    )
    assert (
        bridge._control_public(session.c.state(session.identity), session.owner)[
            "next_sequence"
        ]
        == 2
    )
    assert "lease_id" not in bridge._control_public(
        session.c.state(session.identity), replace(session.owner, tab_id="other-tab")
    )


def test_human_stale_frame_is_rejected_before_native_dispatch_and_consumes_sequence(
    session,
):
    session.bind()
    state = session.human()
    count = len(session.executor.requests)
    body = {
        **session.body(state),
        "sequence": 1,
        "frame_id": "missing",
        "viewport": {"width": 1280, "height": 720},
        "operation": "press",
        "arguments": {"key": "Enter"},
    }
    assert bridge._human_input(session.owned, session.owner, body) == {
        "success": False,
        "outcome": "rejected",
        "sequence": 1,
    }
    assert len(session.executor.requests) == count


def test_return_requires_terminal_old_run_and_sensitive_fields_empty(
    session, monkeypatch
):
    session.bind()
    state = session.human()
    context = session.body(state)
    body = {
        "session_id": "session",
        "browser_owner": {"principal_id": "alice", "conversation_id": "conversation"},
        "browser_context": context,
    }
    session.value._run_statuses["old-run"]["status"] = "running"
    assert (
        bridge.validate_browser_context(session.value, body, "fresh", "fresh-key")
        == "browser_context_rejected"
    )
    session.value._run_statuses["old-run"]["status"] = "completed"
    monkeypatch.setattr(session.owned, "evaluate", lambda script, **kw: True)
    assert (
        bridge.validate_browser_context(session.value, body, "fresh", "fresh-key")
        == "browser_context_rejected"
    )
    monkeypatch.setattr(session.owned, "evaluate", lambda script, **kw: False)
    assert (
        bridge.validate_browser_context(
            session.value, body, "fresh", "fresh-key", admit=True
        )
        is None
    )
    assert session.c.state(session.identity).admitted_run.run_id == "fresh"
    with pytest.raises(control.ControlRejected, match="run_mismatch"):
        session.c.reserve_agent(
            session.identity, session.run, "old-run-is-never-resumed"
        )


def test_saved_vault_values_are_redacted_as_string_leaves_before_json_escaping(
    monkeypatch,
):
    recorded = []
    monkeypatch.setattr(
        bridge,
        "_controller",
        SimpleNamespace(record_page=lambda *args: recorded.append(args[1])),
    )
    monkeypatch.setattr(bridge, "_vault_redaction_values", set())
    for marker in [
        'Synthetic"Quote!',
        "Synthetic\\Backslash!",
        "Synthetic\nLinebreak!",
    ]:
        bridge.register_vault_redaction_value(marker)
        output = bridge._redacted(
            {
                "title": marker,
                "items": [{"snapshot": marker}],
                "url": "https://fixture.invalid/",
            }
        )
        assert marker not in json.dumps(output)
        assert output["title"] == "[REDACTED]"
        assert output["items"][0]["snapshot"] == "[REDACTED]"
        owned = bridge.OwnedBrowser(
            "qualification",
            {},
            1234,
            123.0,
            SimpleNamespace(submit_metadata=lambda key: object()),
        )
        owned.handle = lambda handle: SimpleNamespace(
            legacy={
                "success": True,
                "data": {
                    "result": {
                        "url": "https://fixture.invalid/",
                        "title": "A" * 490 + marker,
                        "width": 1280,
                        "height": 720,
                    }
                },
            },
        )
        page = owned.metadata()
        assert "Synthetic" not in page["title"]
        assert recorded[-1] == page


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("launch_error", [None, KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_failed_native_bootstrap_retires_only_with_positive_process_identity(
    session, monkeypatch, tmp_path, verified, launch_error
):
    # Keep the real launch/failure path with an invalid ACK or interrupted launch.
    browser_session = ModuleType("tools.browser_tool_session")
    browser_session._session_record = lambda *args: {
        "session_name": "h_0123456789",
        "features": args[2],
        "bb_session_id": None,
        "cdp_url": None,
    }
    browser_session._read_browser_daemon_pid = lambda *args: 4321
    monkeypatch.setitem(sys.modules, browser_session.__name__, browser_session)
    session.browser._socket_safe_tmpdir = lambda: str(tmp_path)
    lifecycle = session.lifecycle
    lifecycle._write_owner_pid = lambda *args: None
    lifecycle._start_browser_cleanup_thread = lambda: None
    lifecycle._verify_reapable_browser_daemon = lambda *args: verified
    gone = []
    lifecycle._kill_verified_daemon = lambda *args: gone.append(True)

    def release(sid, record):
        session.browser._active_sessions.pop(sid, None)

    lifecycle._release_session_resources = release
    monkeypatch.setattr(bridge, "_pid_gone", lambda *args: bool(gone))
    psutil = ModuleType("psutil")
    psutil.Process = lambda pid: SimpleNamespace(create_time=lambda: 123.0)
    monkeypatch.setitem(sys.modules, psutil.__name__, psutil)
    monkeypatch.setattr(
        bridge,
        "_browser_configuration",
        {
            "agent_browser_path": "/qualified/native",
            "chromium_path": "/qualified/chrome",
            "empty_config_path": "/qualified/config",
        },
    )
    launches = []
    interruption = launch_error() if launch_error is not None else None

    def launch(argv, **kwargs):
        launches.append((argv, kwargs["umask"]))
        if interruption is not None:
            raise interruption
        return SimpleNamespace(returncode=0, stdout=b"invalid JSON")

    monkeypatch.setattr(bridge.subprocess, "run", launch)
    expected = launch_error or control.ControlRejected
    with pytest.raises(expected) as rejected:
        bridge._launch_owned("conversation", "session", "alice")
    if interruption is not None:
        assert rejected.value is interruption
    else:
        assert str(rejected.value) == "browser_launch_failed"
    assert launches[0][0][-2:] == ["--", "about:blank"] and launches[0][1] == 0o077
    assert ("session" not in session.browser._active_sessions) is verified
    assert (
        not bridge._owned_browsers
        and session.c.current("conversation", "session", "alice") is None
    )
    if not verified:
        with pytest.raises(
            control.ControlRejected, match="previous_generation_unresolved"
        ):
            bridge._launch_owned("conversation", "session", "alice")
        assert len(launches) == 1


def test_reconnect_pause_requires_matched_native_ack_before_a_new_lease(session):
    session.bind()
    taken = session.human()
    receipt = session.c.reserve_input(
        session.identity, session.owner, taken.lease.lease_id, taken.revision, 1
    )
    with pytest.raises(control.ControlRejected, match="native_ack_pending"):
        bridge._pause_owned(session.owned, session.owner)
    assert session.c.state(session.identity).mode == "human"
    handle = session.owned.channel.submit_input(
        receipt.command_id, "press", {"key": "Enter"}
    )
    result = session.owned.handle(handle)
    session.c.complete_input(
        session.identity,
        taken.lease.lease_id,
        1,
        receipt.command_id,
        outcome=result.outcome,
    )
    paused = bridge._pause_owned(session.owned, session.owner)
    assert (
        paused.mode == "paused"
        and bridge._control_public(paused, session.owner)["can_take"]
    )
    fresh = session.c.request_takeover(
        session.identity,
        session.owner,
        "reconnect",
        revision=paused.revision,
        auth_expires_at=time.time() + 600,
    )
    human = bridge._fence_takeover(session.owned, fresh)
    assert human.mode == "human" and human.lease.lease_id != taken.lease.lease_id
    assert human.last_sequence == 0
    assert sum(r["action"] == "press" for r in session.executor.requests) == 1


def test_reconnect_never_clears_a_native_uncertain_hold(session):
    session.bind()
    taken = session.human()
    receipt = session.c.reserve_input(
        session.identity, session.owner, taken.lease.lease_id, taken.revision, 1
    )
    session.c.complete_input(
        session.identity,
        taken.lease.lease_id,
        1,
        receipt.command_id,
        outcome="uncertain",
    )
    with pytest.raises(control.ControlRejected, match="native_ack_pending"):
        bridge._pause_owned(session.owned, session.owner)
    state = session.c.state(session.identity)
    assert (
        state.mode == "recovering"
        and state.active_command.command_id == receipt.command_id
        and state.lease is None
    )


def test_maintenance_hold_does_not_renew_native_activity_through_observer_metadata(
    session, monkeypatch
):
    session.bind()
    session.owned.metadata()
    count = len(session.executor.requests)
    monkeypatch.setattr(bridge, "maintenance_held", lambda: True)
    assert session.call("status")[0] == 200
    assert len(session.executor.requests) == count


def test_native_page_title_whitespace_is_normalized_before_web_status(session):
    session.bind()

    def result(command):
        return success(
            command,
            {
                "result": {
                    "url": "https://fixture.invalid/",
                    "title": "  First\nSecond\tTitle\x00  ",
                    "width": 1280,
                    "height": 720,
                }
            },
        )

    session.executor.handler = result
    page = session.owned.metadata()
    assert page["title"] == "First Second Title"


def test_streaming_observe_admission_never_transfers_human_control(session,monkeypatch):
    async def scenario():
        session.bind();state=session.human()
        runtime=SimpleNamespace(boundary=SimpleNamespace(input_lock=asyncio.Lock()),observers={},handover=None)
        async def ensure(*args):return runtime
        monkeypatch.setattr(bridge,'_streaming',SimpleNamespace(runtime=runtime,ensure=ensure))
        body={'session_id':'session','browser_owner':{'principal_id':'alice','conversation_id':'conversation'},'browser_context':session.body(state)}
        assert await bridge.validate_browser_context_async(session.value,body,'observer','observer-key',admit=True)=='browser_context_rejected'
        body['browser_context']['observation_only']=True
        assert await bridge.validate_browser_context_async(session.value,body,'observer','observer-key',admit=True)=='browser_context_rejected'
        state=session.c.observation_mode(session.identity,session.owner,state.lease.lease_id,state.revision,'observe')
        body['browser_context']={**session.body(state),'observation_only':True}
        assert await bridge.validate_browser_context_async(session.value,body,'observer','observer-key',admit=True) is None
        assert session.c.state(session.identity).mode=='human'
        assert session.c.state(session.identity).admitted_run==session.run
        assert runtime.observers[('observer','observer-key')]==(session.owner,state.lease.lease_id,state.lease.observation_epoch)
        with pytest.raises(control.ControlRejected):session.c.reserve_agent(session.identity,session.run,'old-mutation')
    asyncio.run(scenario())


def test_streaming_return_requires_explicit_return_and_typed_drain_proof(session,monkeypatch):
    async def scenario():
        session.bind();state=session.human()
        runtime=SimpleNamespace(observers={},handover=None)
        async def viewer(owner):return SimpleNamespace(owner=owner)
        async def handback(viewer,*,lease_id,revision):
            after=session.c.begin_return(session.identity,viewer.owner,lease_id,revision)
            runtime.handover=control.HumanReturnObservation(session.identity,viewer.owner,after.revision,True)
        runtime.viewer=viewer;runtime.boundary=SimpleNamespace(handback=handback)
        async def ensure(*args):return runtime
        monkeypatch.setattr(bridge,'_streaming',SimpleNamespace(runtime=runtime,ensure=ensure))
        body={'session_id':'session','browser_owner':{'principal_id':'alice','conversation_id':'conversation'},'browser_context':session.body(state)}
        assert await bridge.validate_browser_context_async(session.value,body,'fresh','fresh-key',admit=True)=='browser_context_rejected'
        body['browser_context']['return_to_agent']=True
        assert await bridge.validate_browser_context_async(session.value,body,'fresh','fresh-key') is None
        assert session.c.state(session.identity).mode=='human'
        assert await bridge.validate_browser_context_async(session.value,body,'fresh','fresh-key',admit=True) is None
        assert session.c.state(session.identity).mode=='agent'
        assert session.c.state(session.identity).admitted_run.run_id=='fresh'
        assert runtime.handover is None
    asyncio.run(scenario())


def test_second_stream_identity_cannot_retire_existing_browser(session,monkeypatch):
    session.bind()
    monkeypatch.setitem(sys.modules,'psutil',ModuleType('psutil'))
    monkeypatch.setitem(sys.modules,'tools.browser_tool_session',ModuleType('tools.browser_tool_session'))
    retired=[]
    monkeypatch.setattr(bridge,'_streaming',SimpleNamespace(retire=lambda:retired.append(True)))
    with pytest.raises(control.ControlRejected,match='browser_control_busy'):
        bridge._launch_owned('other-conversation','other-session','alice')
    assert not retired
    assert bridge._owned_browsers['session'] is session.owned
    assert session.browser._active_sessions=={}


def test_close_revokes_before_transport_shutdown(session,monkeypatch):
    session.bind();gone=[False]
    monkeypatch.setattr(bridge,'_pid_gone',lambda *args:gone[0])
    stopped=[]
    async def stop():
        assert session.c.state(session.identity).mode=='paused'
        stopped.append(True);gone[0]=True
    runtime=SimpleNamespace(stop=stop)
    async def ensure(*args):return runtime
    monkeypatch.setattr(bridge,'_streaming',SimpleNamespace(ensure=ensure,retire=lambda:None))
    status,payload=session.call('close',session.body())
    assert stopped==[True]
    assert status==200 and payload['state']=='idle'


def test_positive_retirement_also_clears_retained_process_bookkeeping(session,monkeypatch):
    session.bind()
    session.c.retire_browser(session.identity,control.RetirementObservation(session.identity,True,True))
    monkeypatch.setattr(bridge,'_pid_gone',lambda *args:True)
    owned,state=bridge._current_owned('conversation','session','alice')
    assert owned is None and state.retired
    assert 'session' not in bridge._owned_browsers
    assert session.released==['session']


@pytest.mark.parametrize('failure_type', [ValueError, KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_display_failure_before_native_spawn_does_not_poison_session(session,monkeypatch,tmp_path,failure_type):
    monkeypatch.setitem(sys.modules,'psutil',ModuleType('psutil'))
    module=ModuleType('tools.browser_tool_session')
    module._session_record=lambda *args:{'session_name':'h_0123456789'}
    module._read_browser_daemon_pid=lambda *args:None
    monkeypatch.setitem(sys.modules,module.__name__,module)
    monkeypatch.setattr(session.browser,'_socket_safe_tmpdir',lambda:str(tmp_path),raising=False)
    monkeypatch.setattr(session.lifecycle,'_write_owner_pid',lambda *args:None,raising=False)
    monkeypatch.setattr(session.lifecycle,'_start_browser_cleanup_thread',lambda:None,raising=False)
    monkeypatch.setattr(bridge,'_browser_configuration',{'chromium_path':'/qualified/chrome','agent_browser_path':'/qualified/native','empty_config_path':'/qualified/empty.json'})
    retired=[]
    failure = failure_type('display_unavailable')
    def fail(*args):raise failure
    monkeypatch.setattr(bridge,'_streaming',SimpleNamespace(launch=fail,retire=lambda:retired.append(True)))
    expected = control.ControlRejected if failure_type is ValueError else failure_type
    with pytest.raises(expected) as rejected:
        bridge._launch_owned('conversation','session','alice')
    if failure_type is ValueError:
        assert str(rejected.value) == 'browser_launch_failed'
    else:
        assert rejected.value is failure
    assert session.browser._active_sessions=={}
    assert not retired


def test_stream_service_authentication_precedes_body_and_runtime_access(session, monkeypatch):
    async def scenario():
        denial = Response({'error': 'unauthorized'}, status=401)
        session.value._check_auth = lambda req: denial
        async def forbidden_json():
            pytest.fail('unauthenticated body was parsed')
        req = SimpleNamespace(json=forbidden_json)
        monkeypatch.setattr(bridge, '_streaming', object())
        response = await bridge.handle_browser_session(
            session.value, req, operation='open', api_server=None)
        assert response is denial
    asyncio.run(scenario())


@pytest.mark.parametrize('invalid', ['expiry', 'generation', 'principal'])
def test_invalid_stream_binding_never_reaches_runtime(session, monkeypatch, invalid):
    session.bind()
    body = session.body()
    if invalid == 'expiry':
        body['auth_expires_at'] = 0
    elif invalid == 'generation':
        body['generation'] = 'stale-generation'
    else:
        body['owner']['principal_id'] = 'other-owner'
    async def forbidden_ensure(*args):
        pytest.fail('invalid binding reached stream runtime')
    monkeypatch.setattr(bridge, '_streaming', SimpleNamespace(ensure=forbidden_ensure))
    status, payload = session.call('status', body)
    assert status == 409
    assert payload['error'] == 'browser_control_unavailable'


@pytest.mark.parametrize("failure", [
    native.NativeRejected("browser_metadata_unavailable"),
    ValueError("browser_metadata_unavailable"),
])
def test_stream_status_preserves_private_control_without_stale_page_metadata(session, monkeypatch, failure):
    session.bind()
    # Record an agent-mode page first, then transition to Private human mode.
    session.owned.metadata()
    assert session.owned.current_page is not None
    state = session.human()
    assert session.owned.current_page is None  # Entering Private clears owned.current_page!

    async def viewer(owner):
        return SimpleNamespace(token="v" * 48)
    runtime = SimpleNamespace(
        viewer=viewer,
        boundary=SimpleNamespace(input_owner=None, input_token=None, authorized=lambda token: False),
    )
    async def ensure(*args):
        return runtime
    monkeypatch.setattr(bridge, "_streaming", SimpleNamespace(ensure=ensure))

    def unavailable():
        raise failure
    monkeypatch.setattr(session.owned, "metadata", unavailable)

    # In Private mode, metadata() is not even invoked and url/title/page_context stay None.
    status, payload = session.call("status", session.body(state))
    assert status == 200
    assert payload["state"] == "live"
    assert payload["generation"] == session.identity.generation
    assert payload["stream"]["token"] == "v" * 48
    assert payload["url"] is None
    assert payload["title"] is None
    assert payload["page_context"] == {"current": None, "previous": None}
    assert session.c.state(session.identity) == state
    assert payload["control"]["observation_mode"] == "private"

    # In Observe mode, browser_metadata_unavailable clears stale current_page/viewport while keeping stream live!
    obs_state = session.c.observation_mode(session.identity, session.owner, state.lease.lease_id, state.revision, "observe")
    session.owned.current_page = {"url": "https://stale.invalid/", "title": "Stale"}
    status_obs, payload_obs = session.call("status", session.body(obs_state))
    assert status_obs == 200
    assert payload_obs["url"] is None
    assert payload_obs["page_context"]["current"] is None
    assert payload_obs["viewport"] is None


def test_private_and_paused_modes_suppress_metadata_and_clear_on_transitions(session, monkeypatch):
    """Item 16: Private & Paused modes never call submit_metadata, clear owned.current_page, and suppress url/title/page_context."""
    session.bind()
    session.owned.metadata()
    assert session.owned.current_page == {"url": "https://fixture.invalid/page", "title": "Fixture"}

    # Enter Private mode -> owned.current_page cleared, status does NOT run submit_metadata.
    state = session.human()
    assert session.owned.current_page is None
    count_before = len(session.executor.requests)
    code, payload = session.call("status", session.body(state))
    assert code == 200
    assert len(session.executor.requests) == count_before  # zero submit_metadata calls!
    assert payload["url"] is None and payload["title"] is None
    assert payload["page_context"] == {"current": None, "previous": None}

    # Transition Private -> Pause -> owned.current_page cleared, paused status suppresses all page fields & skips submit_metadata.
    paused = bridge._pause_owned(session.owned, session.owner)
    assert paused.mode == "paused"
    assert bridge.suppress_private_page_observation(paused) is True
    assert session.owned.current_page is None
    count_paused = len(session.executor.requests)
    code_p, payload_p = session.call("status", session.body(paused))
    assert code_p == 200
    assert len(session.executor.requests) == count_paused
    assert payload_p["url"] is None and payload_p["title"] is None
    assert payload_p["page_context"] == {"current": None, "previous": None}

    # Direct owned.metadata() during Paused mode is also a no-op and clears current_page.
    session.owned.current_page = {"url": "https://private.invalid/", "title": "Leak"}
    assert session.owned.metadata() is None
    assert session.owned.current_page is None
    assert len(session.executor.requests) == count_paused


def test_reset_validates_generation_runs_sync_reset_in_thread_and_clears_retired_page_history(session, monkeypatch):
    """Item 16: Stale generation rejected before close; idle reset clears retired previous_page; sync reset_profile runs off event loop under _browser_lock."""
    session.bind()
    session.owned.metadata()
    assert session.c.state(session.identity).current_page is not None

    # 1. Stale generation on live reset is rejected BEFORE closing!
    stale_body = {**session.body(), "generation": "wrong-generation"}
    code_stale, _ = session.call("reset", stale_body)
    assert code_stale == 409
    assert not any(r["action"] == "close" for r in session.executor.requests)

    # 2. Close normally so browser is idle with retired previous_page populated!
    def gone(pid, started):
        return bool(session.executor.requests and session.executor.requests[-1]["action"] == "close")
    monkeypatch.setattr(bridge, "_pid_gone", gone)
    code_close, payload_close = session.call("close", session.body())
    assert code_close == 200
    assert payload_close["page_context"]["previous"] == {"url": "https://fixture.invalid/page", "title": "Fixture"}
    assert session.c.state(session.identity).retired is True
    assert session.c.state(session.identity).previous_page is not None

    # 3. Idle reset runs synchronous reset_profile in worker thread under _browser_lock AND clears retired previous_page!
    reset_threads = []
    main_tid = threading.get_ident()

    def sync_reset_profile(_br):
        reset_threads.append(threading.get_ident())
        # Verify _browser_lock is held (non-blocking re-acquire on same thread succeeds; would fail from another thread).
        assert bridge._browser_lock._is_owned()

    monkeypatch.setattr(bridge, "_streaming", SimpleNamespace(reset_profile=sync_reset_profile))
    code_reset, payload_reset = session.call("reset")
    assert code_reset == 200
    assert payload_reset["profile_reset"] is True
    assert reset_threads and reset_threads[0] != main_tid

    # Idle status after reset MUST NOT resurrect previous_page!
    code_status, payload_status = session.call("status")
    assert code_status == 200
    assert payload_status["page_context"] == {"current": None, "previous": None}
    assert session.c.state(session.identity).previous_page is None

    # Launching a brand new generation after reset MUST NOT inherit old previous_page!
    new_ident = control.BrowserIdentity("conversation", "session", "generation-2")
    bound = session.c.bind_browser(new_ident, None, "alice", native_name="h_abcdef0123", native_pid=2345, native_started=200.0)
    assert bound.previous_page is None


def test_p1_5_browser_files_loaded_via_sibling_loader_without_preloaded_sys_module(session, monkeypatch):
    """P1-5: bridge.py loads browser_files.py via _load_sibling_module even when radhouse_browser_file_bridge is absent from sys.modules."""
    monkeypatch.delitem(sys.modules, "radhouse_browser_file_bridge", raising=False)
    bridge._control_sibling_cache.pop("radhouse_browser_file_bridge", None)
    loaded = bridge._load_sibling_module("radhouse_browser_file_bridge", "browser_files.py")
    assert callable(getattr(loaded, "agent_upload", None))
    assert callable(getattr(loaded, "collect", None))
    assert callable(getattr(loaded, "human", None))


@pytest.mark.parametrize("failure", [
    native.NativeChannelError("native_connection_lost"),
    native.NativeRejected("native_ack_pending"),
])
def test_stream_metadata_fallback_does_not_hide_transport_or_ack_failure(session, monkeypatch, failure):
    session.bind()
    monkeypatch.setattr(bridge, "_streaming", object())
    def unavailable():
        raise failure
    monkeypatch.setattr(session.owned, "metadata", unavailable)
    with pytest.raises(type(failure), match=str(failure)):
        bridge._metadata_observation(session.owned)


def test_nonstream_metadata_rejection_stays_strict(session, monkeypatch):
    session.bind()
    monkeypatch.setattr(bridge, "_streaming", None)
    def unavailable():
        raise native.NativeRejected("browser_metadata_unavailable")
    monkeypatch.setattr(session.owned, "metadata", unavailable)
    with pytest.raises(native.NativeRejected, match="browser_metadata_unavailable"):
        bridge._metadata_observation(session.owned)
