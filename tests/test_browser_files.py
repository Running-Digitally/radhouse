"""Synthetic originals exercise durable intake and the closed guest protocol."""
import asyncio
import base64
import hashlib
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from radhouse.chat.browser_files import BrowserFiles
from radhouse.chat.store import ChatStore
from radhouse.chat.types import Rejected

spec = importlib.util.spec_from_file_location("guest_browser_files_test", Path(__file__).parents[1] / "runtime/selkies/browser_files.py")
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)


@pytest.mark.parametrize("detached", [False, True])
def test_attachment_failure_requires_a_positive_detach_to_keep_browser_live(tmp_path, detached):
    async def scenario():
        files = guest.Files(tmp_path / "files", "a" * 32)
        entered, release = asyncio.Event(), asyncio.Event()
        async def call(method, params=None, session=None):
            entered.set()
            await release.wait()
            raise ValueError("synthetic_command_failure")
        files.call = call
        await files.event({"method": "Target.attachedToTarget", "params": {
            "sessionId": "transient", "targetInfo": {"type": "page", "targetId": "target"}}})
        await entered.wait()
        if detached:
            await files.event({"method": "Target.detachedFromTarget", "params": {"sessionId": "transient"}})
        release.set()
        await asyncio.gather(*list(files.tasks))
        assert files.faulted is (not detached)
        assert ("transient" in files.sessions) is (not detached)
        await files.close()
    asyncio.run(scenario())


def test_detach_before_attachment_task_runs_does_not_restore_a_stale_session(tmp_path):
    async def scenario():
        files = guest.Files(tmp_path / "files", "a" * 32)
        async def forbidden(*args, **kwargs):
            raise AssertionError("A detached session must not receive a command")
        files.call = forbidden
        await files.event({"method": "Target.attachedToTarget", "params": {
            "sessionId": "transient", "targetInfo": {"type": "page", "targetId": "target"}}})
        await files.event({"method": "Target.detachedFromTarget", "params": {"sessionId": "transient"}})
        await asyncio.gather(*list(files.tasks))
        assert not files.sessions and not files.faulted
        await files.close()
    asyncio.run(scenario())


def original(store, *, owner="alice", private=True, data=b"synthetic file", name="private.txt"):
    identity = str(uuid4())
    stream, path = store.begin_upload(owner, identity, name)
    with stream:
        stream.write(data); stream.flush(); os.fsync(stream.fileno())
    return store.commit_upload(owner, identity, name, path, "text/plain", "text", hashlib.sha256(data).hexdigest(), len(data),
        browser={"private": private, "producer": "user", "origin": "browser", "created_at": 1000})


def turn(store, request):
    from tests.test_chat_library import saved_turn
    value = saved_turn(store, request, (), now=1001)
    with store.connection() as db:
        db.execute("UPDATE turns SET status='running',retry_until=2000,tool_policy=? WHERE request_id=?", ('["document_read","document_search"]', request))
        row = dict(db.execute("SELECT * FROM turns WHERE request_id=?", (request,)).fetchone())
    return row


def test_private_file_is_owner_visible_and_requires_share_for_future_grant(tmp_path):
    store = ChatStore(tmp_path / "chat.db")
    item = original(store)
    assert store.library("alice")["files"][0]["private"] is True
    assert store.library("bob")["files"] == []
    with pytest.raises(Rejected):
        store.assistant_upload("alice", item.file_id)
    with pytest.raises(Rejected):
        store.share_browser_file("bob", item.file_id)
    first = store.document_grant_for_turn(turn(store, "before-share"))
    assert item.file_id not in store.document_grant(first, 1002)["files"]
    store.share_browser_file("alice", item.file_id)
    assert store.assistant_upload("alice", item.file_id).sha256 == item.sha256
    assert item.file_id not in store.document_grant(first, 1002)["files"]  # Frozen grants cannot grow.
    second = store.document_grant_for_turn(turn(store, "after-share"))
    assert store.document_grant(second, 1002)["files"][item.file_id] == item.sha256


class DownloadRelay:
    def __init__(self, data):
        self.data = data; self.acked = False; self.fail_ack = False; self.bad_chunk = False; self.offsets = []
        self.discarded = False
        self.fail_read_at = None
        self.item = {"id": "b" * 32, "name": "example.bin", "private": 1, "producer": "user",
            "state": "completed", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def browser_session(self, session, operation, body):
        assert body["collector"] == "alice" and operation == "files"
        value = body["file"]
        if body["launch_id"] is None:
            return {"launches": [{"launch_id": "a" * 32, "generation": "generation"}]}
        if value["action"] == "list":
            return {"downloads": [] if self.acked or self.discarded else [self.item]}
        if value["action"] == "discard":
            self.discarded = True
            return {"discarded": True}
        if value["action"] == "ack":
            if self.fail_ack:
                self.fail_ack = False
                raise OSError("synthetic lost ack")
            assert value["sha256"] == self.item["sha256"]
            self.acked = True; return {"saved": True}
        offset = value["offset"]; self.offsets.append(offset)
        if offset == self.fail_read_at:
            raise TimeoutError("synthetic collector disconnect")
        data = self.data[offset:offset + 32768]
        if self.bad_chunk:
            data = b"x" * len(data)
        return {"offset": offset, "size": len(self.data), "sha256": self.item["sha256"], "data": base64.b64encode(data).decode()}


def collector(tmp_path, data):
    store = ChatStore(tmp_path / "chat.db")
    store.browser_session("alice", create=True)
    relay = DownloadRelay(data)
    browser = SimpleNamespace(store=store, owner_id="alice", hermes=relay, clock=lambda: 1000)
    return BrowserFiles(browser), relay


def test_intake_streams_original_and_reconciles_commit_before_lost_ack(tmp_path):
    data = bytes(range(256)) * 1025
    files, relay = collector(tmp_path, data)
    relay.fail_ack = True
    with pytest.raises(OSError):
        files.collect()
    page = files.store.library("alice")["files"]
    assert len(page) == 1 and page[0]["private"] is True
    assert files.store.upload("alice", page[0]["file_id"]).data.read_bytes() == data
    # Recreate the web-side collector, as after a web process restart.
    BrowserFiles(files.browser).collect()
    assert relay.acked and len(files.store.library("alice")["files"]) == 1
    assert max(relay.offsets) > 32768


def test_digest_failure_never_publishes_or_acknowledges(tmp_path):
    files, relay = collector(tmp_path, b"original" * 10000)
    relay.bad_chunk = True
    with pytest.raises(Rejected, match="browser_download_digest_mismatch"):
        files.collect()
    assert relay.discarded and not relay.acked and not files.store.library("alice")["files"]
    assert not list(files.store.files_path.iterdir())


@pytest.mark.parametrize("over_limit", [False, True])
def test_collector_discards_oversize_or_disconnected_download_without_admission(tmp_path, monkeypatch, over_limit):
    if over_limit:
        monkeypatch.setenv("RADHOUSE_BROWSER_DOWNLOAD_MAX_BYTES", "1024")
    files, relay = collector(tmp_path, b"x" * 65536)
    relay.fail_read_at = 32768
    with pytest.raises(Rejected if over_limit else TimeoutError):
        files.collect()
    assert relay.offsets == ([] if over_limit else [0, 32768])
    assert relay.discarded and not relay.acked
    assert not list(files.store.files_path.iterdir())
    assert not files.store.library("alice")["files"]


@pytest.mark.parametrize("revoke", [False, True])
def test_library_upload_streams_only_selected_original_and_rechecks_session(tmp_path, revoke):
    store = ChatStore(tmp_path / "chat.db")
    data = b"selected bytes" * 5000
    item = original(store, data=data)
    calls = []
    def call(session, tab, operation, body):
        value = body["file"]; calls.append(value)
        if value["action"] == "write":
            return {"offset": value["offset"] + len(base64.b64decode(value["data"]))}
        return {"accepted": True, "applied": True}
    browser = SimpleNamespace(store=store, owner_id="alice", _call=call)
    files = BrowserFiles(browser)
    def check():
        if revoke and any(value["action"] == "write" for value in calls):
            raise Rejected("authentication_required", 401)
    if revoke:
        with pytest.raises(Rejected):
            files.upload("session", "tab", {}, item.file_id, "a" * 32, "https://example.org/upload", check)
        assert all(value["action"] != "commit" for value in calls)
    else:
        assert files.upload("session", "tab", {}, item.file_id, "a" * 32, "https://example.org/upload", check)["applied"]
        assert b"".join(base64.b64decode(value["data"]) for value in calls if value["action"] == "write") == data
        assert calls[-1]["action"] == "commit" and max(len(value.get("data", "")) for value in calls) < 44000
    stranger = original(store, owner="other")
    before = len(calls)
    with pytest.raises(Rejected):
        files.upload("session", "tab", {}, stranger.file_id, "a" * 32, "https://example.org/upload", check)
    assert len(calls) == before


def test_only_the_admitted_runs_nonprivate_download_enters_its_existing_grant(tmp_path):
    store = ChatStore(tmp_path / "chat.db")
    saved = turn(store, "active-download")
    token = store.document_grant_for_turn(saved)
    with store.connection() as db:
        db.execute("UPDATE turns SET run_id='run-1' WHERE seq=?", (saved["seq"],))
        db.execute("UPDATE document_grants SET bound_run_id='run-1' WHERE token=?", (token,))
    for private in (True, False):
        identity = str(uuid4()); data = b"downloaded original"
        stream, path = store.begin_upload("alice", identity, "download.txt")
        with stream: stream.write(data)
        store.commit_upload("alice", identity, "download.txt", path, "text/plain", "text", hashlib.sha256(data).hexdigest(), len(data),
            browser={"private": private, "producer": "assistant", "origin": "browser", "created_at": 1000, "run_id": "run-1"})
        assert (identity in store.document_grant(token, 1002)["files"]) is (not private)
    assert len(store.history("alice")["turns"][0]["shared_files"]) == 1


@pytest.mark.parametrize("value", [
    {"action": "exec", "command": "id"}, {"action": "read", "id": "../secret", "offset": 0},
    {"action": "read", "id": "a" * 32, "offset": -1},
    {"action": "write", "id": "a" * 32, "offset": 0, "data": "!"},
    {"action": "write", "id": "a" * 32, "offset": 0, "data": base64.b64encode(b"x" * 32769).decode()},
    {"action": "list", "path": "/etc/passwd"},
])
def test_file_protocol_rejects_non_capability_input(value):
    with pytest.raises(ValueError):
        guest.validate(value)


def test_guest_upload_refuses_navigation_and_changed_chunks(tmp_path):
    async def scenario():
        files = guest.Files(tmp_path / "files", "a" * 32)
        chooser = {"id": "b" * 32, "destination": "https://example.org/upload", "multiple": False}
        async def state(): return chooser
        files.chooser_state = state
        data = b"example"
        begin = {"action": "begin", "id": "c" * 32, "chooser": "b" * 32,
            "destination": chooser["destination"], "name": "file.txt", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        await files.execute(begin)
        chunk = {"action": "write", "id": "c" * 32, "offset": 0, "data": base64.b64encode(data).decode()}
        assert await files.execute(chunk) == {"offset": len(data)}
        assert await files.execute(chunk) == {"offset": len(data)}
        with pytest.raises(ValueError, match="upload_conflict"):
            await files.execute({**chunk, "data": base64.b64encode(b"changed").decode()})
        chooser["destination"] = "https://elsewhere.example/"
        with pytest.raises(ValueError, match="file_chooser_changed"):
            await files.execute({"action": "commit", "id": "c" * 32})
        await files.close()
    asyncio.run(scenario())


def test_guest_download_outbox_survives_close_and_refuses_symlinks(tmp_path):
    async def scenario():
        root = tmp_path / "files"
        files = guest.Files(root, "a" * 32)
        guid = str(uuid4()); data = b"synthetic download"
        await files.event({"method": "Browser.downloadWillBegin", "params": {"guid": guid, "suggestedFilename": "../../secret"}})
        path = files.downloads / guid
        path.write_bytes(data)
        await progress(files, guid, "completed", len(data), len(data))
        await files.close()
        files = guest.Files(root, "a" * 32)
        listing = await files.execute({"action": "list"})
        item = listing["downloads"][0]
        assert item["private"] == 1 and item["name"] == "download.bin"
        value = {"action": "read", "id": guid.replace("-", ""), "offset": 0}
        assert base64.b64decode((await files.execute(value))["data"]) == data
        path.unlink(); path.symlink_to(tmp_path / "other")
        (tmp_path / "other").write_bytes(b"secret")
        with pytest.raises(OSError):
            await files.execute(value)
        path.unlink();path.write_bytes(data)
        ack = {"action": "ack", "id": item["id"], "sha256": item["sha256"]}
        assert await files.execute(ack) == await files.execute(ack) == {"saved": True}
        assert not (await files.execute({"action": "list"}))["downloads"]
        await files.close()
    asyncio.run(scenario())


async def progress(files, guid, state, received, total=0):
    await files.event({"method": "Browser.downloadProgress",
        "params": {"guid": guid, "state": state, "receivedBytes": received, "totalBytes": total}})


@pytest.mark.parametrize("failure", [
    "declared_size", "cumulative_size", "fractional", "boolean", "idle", "cancel", "disconnect",
])
def test_browser_discards_partial_and_late_final_after_failed_download(tmp_path, monkeypatch, failure):
    async def scenario():
        now = [10]
        monkeypatch.setenv("RADHOUSE_BROWSER_DOWNLOAD_MAX_BYTES", "65536")
        monkeypatch.setenv("RADHOUSE_BROWSER_DOWNLOAD_RATE_BYTES", "32768")
        monkeypatch.setenv("RADHOUSE_BROWSER_DOWNLOAD_IDLE_SECONDS", "2")
        files = guest.Files(tmp_path / "outbox", "a" * 32, clock=lambda: now[0])
        guid = str(uuid4())
        files.begin_download({"guid": guid, "suggestedFilename": "fixture.bin"})
        partial = files.downloads / (guid + ".crdownload")
        partial.write_bytes(b"partial")
        if failure == "declared_size":
            await progress(files, guid, "inProgress", 1, 65537)
        elif failure == "cumulative_size":
            await progress(files, guid, "inProgress", 65537)
        elif failure == "fractional":
            await progress(files, guid, "inProgress", 1, 2.5)
        elif failure == "boolean":
            await progress(files, guid, "inProgress", True, 2)
        elif failure == "idle":
            await progress(files, guid, "inProgress", 1)
            now[0] += 1
            await progress(files, guid, "inProgress", 1)
            now[0] += 1
            watchdog = asyncio.create_task(files.watch_downloads())
            try:
                for _ in range(20):
                    if not partial.exists():
                        break
                    await asyncio.sleep(0.05)
            finally:
                watchdog.cancel()
                await asyncio.gather(watchdog, return_exceptions=True)
        elif failure == "cancel":
            await progress(files, guid, "canceled", 1)
        else:
            class ClosedSocket:
                async def __aiter__(self):
                    if False:
                        yield None
            files.socket = ClosedSocket()
            await files.listen()
            files.socket = None
        assert not partial.exists()
        final = files.downloads / guid
        final.write_bytes(b"late")
        await progress(files, guid, "completed", 4, 4)
        assert not final.exists()
        assert not (await files.execute({"action": "list"}))["downloads"]
        await files.close()
    asyncio.run(scenario())


@pytest.mark.parametrize(("size_mib", "total"), [(96, -1.0), (129, 0.0)])
def test_single_tick_download_checks_bytes_without_rejecting_speed(tmp_path, size_mib, total):
    async def scenario():
        now = [10.0]
        files = guest.Files(tmp_path / "outbox", "a" * 32, clock=lambda: now[0])
        try:
            guid = str(uuid4())
            size = size_mib * 1024**2
            files.begin_download({"guid": guid, "suggestedFilename": "synthetic.bin"})
            final = files.downloads / guid
            with final.open("wb") as stream:
                stream.truncate(size)
            now[0] += 0.05
            await progress(files, guid, "completed", float(size), total)
            rows = (await files.execute({"action": "list"}))["downloads"]
            if size_mib == 96:
                assert [(row["state"], row["size"]) for row in rows] == [("completed", size)]
                assert final.stat().st_size == size
            else:
                assert not rows
                assert not list(files.downloads.iterdir())
        finally:
            await files.close()
    asyncio.run(scenario())


def test_pacing_does_not_hold_outbox_operation_lock(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setenv("RADHOUSE_BROWSER_DOWNLOAD_RATE_BYTES", str(guest.CHUNK))
        files = guest.Files(tmp_path / "outbox", "a" * 32)
        guid = str(uuid4())
        files.begin_download({"guid": guid, "suggestedFilename": "synthetic.bin"})
        (files.downloads / guid).write_bytes(b"x" * guest.CHUNK)
        await progress(files, guid, "completed", guest.CHUNK, float(guest.CHUNK))
        sleeping, release = asyncio.Event(), asyncio.Event()

        async def pace(seconds):
            assert 1 <= seconds < 1.01
            sleeping.set()
            await release.wait()

        monkeypatch.setattr(guest.asyncio, "sleep", pace)
        reading = asyncio.create_task(files.execute({"action": "read", "id": guid.replace("-", ""), "offset": 0}))
        try:
            await asyncio.wait_for(sleeping.wait(), 1)
            listing = await asyncio.wait_for(files.execute({"action": "list"}), 1)
            assert len(listing["downloads"]) == 1 and not reading.done()
        finally:
            release.set()
            await reading
            await files.close()
    asyncio.run(scenario())


def test_retired_guest_keeps_completed_receipt_and_discards_unconfirmed_rename(tmp_path):
    async def scenario():
        files = guest.Files(tmp_path / "files", "a" * 32)
        completed, partial = str(uuid4()), str(uuid4())
        for guid in (completed, partial):
            await files.event({"method": "Browser.downloadWillBegin", "params": {"guid": guid, "suggestedFilename": "example.bin"}})
        (files.downloads / completed).write_bytes(b"final bytes")
        await progress(files, completed, "completed", 11, 11)
        (files.downloads / partial).write_bytes(b"unconfirmed final")
        (files.downloads / (partial + ".crdownload")).write_bytes(b"partial bytes")
        (files.uploads / "retired-staging").write_bytes(b"unneeded original copy")
        await files.recover_downloads()
        listing = await files.execute({"action": "list"})
        assert len(listing["downloads"]) == 1 and listing["downloads"][0]["id"] == completed.replace("-", "")
        assert not list(files.uploads.iterdir()) and not (files.downloads / (partial + ".crdownload")).exists()
        assert not (files.downloads / partial).exists()
        assert files.db.execute("SELECT state FROM downloads WHERE guid=?", (partial,)).fetchone()[0] == "cancelled"
        await files.execute({"action": "read", "id": completed.replace("-", ""), "offset": 0})
        with files.db:
            files.db.execute("UPDATE download_read_deadlines SET expires_at=0")
        assert files.sweep_read_deadlines() is None
        assert not list(files.downloads.iterdir())
        await files.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("name", ["uploads", "downloads", "files.sqlite3"])
def test_guest_refuses_symlinked_storage_before_reading_files(tmp_path, name):
    root = tmp_path / "files"; root.mkdir(mode=0o700)
    destination = tmp_path / "private"
    if name.endswith("sqlite3"):
        destination.write_bytes(b"not a browser database")
    else:
        destination.mkdir(mode=0o700)
    (root / name).symlink_to(destination)
    with pytest.raises((ValueError, OSError)):
        guest.Files(root, "a" * 32)


def test_incomplete_and_changed_staged_uploads_do_not_reach_the_website(tmp_path):
    async def scenario():
        files = guest.Files(tmp_path / "files", "a" * 32)
        files.chooser = {"id": "b" * 32, "session": "target", "node": 1}
        async def state(): return {"id": "b" * 32, "destination": "https://example.org/upload"}
        files.chooser_state = state
        data = b"correct bytes"
        value = {"action": "begin", "id": "c" * 32, "chooser": "b" * 32, "destination": "https://example.org/upload",
            "name": "example.txt", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        await files.execute(value)
        with pytest.raises(ValueError, match="upload_incomplete"):
            await files.execute({"action": "commit", "id": "c" * 32})
        await files.execute({"action": "write", "id": "c" * 32, "offset": 0, "data": base64.b64encode(b"changed bytes").decode()})
        with pytest.raises(ValueError, match="upload_incomplete"):
            await files.execute({"action": "commit", "id": "c" * 32})
        assert files.chooser is not None
        assert await files.execute({"action": "cancel", "chooser": "b" * 32}) == {"cancelled": True}
        assert files.chooser is None
        await files.close()
    asyncio.run(scenario())


def test_direct_guest_client_mode_enforces_lease_freeze_privacy_thread_safety_and_rejection(tmp_path):
    store = ChatStore(tmp_path / "chat.db")
    store.browser_session("alice", create=True)
    payload = b"forged assistant payload"
    sha = hashlib.sha256(payload).hexdigest()

    class GuestRejected(ValueError):
        pass
    GuestRejected.__name__ = "Rejected"

    class GuestUncertain(RuntimeError):
        pass
    GuestUncertain.__name__ = "Uncertain"

    class StubGuestClient:
        def __init__(self):
            self.launch_id = "a" * 32
            self.calls = []
            self.fail_freeze = False
            self.raise_mode = None
            self.acked = False

        def request(self, operation, *, timeout=15, launch_id=None, **body):
            self.calls.append((operation, launch_id, dict(body)))
            if self.raise_mode == "rejected":
                raise GuestRejected("browser_request_rejected")
            if self.raise_mode == "uncertain":
                raise GuestUncertain("browser_response_unconfirmed")
            if operation == "status":
                return {"state": "running", "faulted": False}
            if operation == "freeze":
                if self.fail_freeze:
                    return {"freeze_id": "1" * 32, "drained": False}
                return {"freeze_id": "1" * 32, "drained": True}
            if operation == "thaw":
                return {"released": True}
            if operation == "files":
                action = body["action"]
                if action == "list":
                    return {
                        "chooser": {"id": "c" * 32, "destination": "https://example.org/upload"},
                        "downloads": [] if self.acked else [{
                            "id": "b" * 32,
                            "name": "forged.txt",
                            "private": 0,
                            "producer": "assistant",
                            "run_id": "forged-run",
                            "state": "completed",
                            "size": len(payload),
                            "sha256": sha,
                        }],
                    }
                if action == "read":
                    return {"offset": 0, "size": len(payload), "sha256": sha,
                            "data": base64.b64encode(payload).decode()}
                if action == "ack":
                    self.acked = True
                    return {"saved": True}
                if action == "commit":
                    return {"applied": True}
                return {"accepted": True}
            raise AssertionError(operation)

    # 1. When hermes/sidecar is wired, BrowserFiles MUST route through sidecar, never direct guest_client.
    sidecar_calls = []
    wired_guest = StubGuestClient()
    wired_browser = SimpleNamespace(
        store=store, owner_id="alice", files_enabled=True, clock=lambda: 1000,
        hermes=SimpleNamespace(browser_session=lambda s, op, body: sidecar_calls.append((s, op, body)) or {"launches": []}),
        _call=lambda s, t, op, body: sidecar_calls.append((s, op, body)) or {"chooser": None},
    )
    wired_files = BrowserFiles(wired_browser, guest_client=wired_guest)
    wired_files.chooser(SimpleNamespace(principal_id="alice"), "tab", {"generation": "g", "revision": 1, "lease_id": "l"})
    wired_files.collect()
    assert len(sidecar_calls) == 2 and wired_guest.calls == []

    # 2. Direct guest_client forces private=True, producer="user", run_id=None (guest cannot forge assistant/public).
    client = StubGuestClient()
    browser = SimpleNamespace(store=store, owner_id="alice", files_enabled=True, clock=lambda: 1000)
    direct = BrowserFiles(browser, guest_client=client)
    direct.collect()
    saved = store.library("alice")["files"]
    assert len(saved) == 1
    assert saved[0]["name"] == "forged.txt"
    assert saved[0]["private"] is True
    assert saved[0]["source"] == "user"
    with pytest.raises(Rejected):
        store.assistant_upload("alice", saved[0]["file_id"])

    # 3. remote() uses explicit launch_id without mutating guest_client.launch_id.
    other_launch = "d" * 32
    direct.remote("sess", other_launch, {"action": "list"})
    assert client.launch_id == "a" * 32
    assert client.calls[-1][1] == other_launch

    # 4. human() enforces owner + lease binding + guest freeze/thaw on commit.
    alice = SimpleNamespace(principal_id="alice")
    bob = SimpleNamespace(principal_id="bob")
    valid_binding = {"generation": "gen-1", "revision": 1, "lease_id": "lease-1"}
    with pytest.raises(Rejected) as owner_err:
        direct.human(bob, "tab", valid_binding, {"action": "list"})
    assert owner_err.value.status == 403
    for bad_binding in ({}, {"generation": "gen-1", "revision": 1, "lease_id": None}, {"generation": "", "revision": 0, "lease_id": "l"}):
        with pytest.raises(Rejected) as lease_err:
            direct.human(alice, "tab", bad_binding, {"action": "list"})
        assert lease_err.value.status == 409
    # Commit wraps in freeze -> files(commit) -> thaw.
    client.calls.clear()
    res = direct.human(alice, "tab", valid_binding, {"action": "commit", "id": "e" * 32})
    assert res == {"applied": True}
    assert [c[0] for c in client.calls] == ["status", "freeze", "files", "thaw"]
    # Unconfirmed freeze blocks commit completely.
    client.calls.clear()
    client.fail_freeze = True
    with pytest.raises(Rejected) as freeze_err:
        direct.human(alice, "tab", valid_binding, {"action": "commit", "id": "e" * 32})
    assert freeze_err.value.status == 409
    assert [c[0] for c in client.calls] == ["status", "freeze"]

    # 5. Guest transport Rejected / Uncertain translate cleanly into radhouse.chat.types.Rejected.
    client.fail_freeze = False
    client.raise_mode = "rejected"
    with pytest.raises(Rejected) as rej_err:
        direct.human(alice, "tab", valid_binding, {"action": "list"})
    assert rej_err.value.status == 409
    client.raise_mode = "uncertain"
    with pytest.raises(Rejected) as unc_err:
        direct.human(alice, "tab", valid_binding, {"action": "list"})
    assert unc_err.value.status == 503


def test_complete_dir_fsync_faults_observer_on_oserror_and_discards_on_cancel(tmp_path, monkeypatch):
    import json
    import threading

    async def scenario():
        # 1. Dir-fsync OSError still escapes complete() and faults listen() instead of silently discarding.
        files = guest.Files(tmp_path / "fsync-err", "a" * 32)
        guid = str(uuid4())
        data = b"dir-fsync-error"
        files.begin_download({"guid": guid, "suggestedFilename": "err.bin"})
        (files.downloads / guid).write_bytes(data)

        def fail_fsync(path):
            raise OSError("synthetic dir fsync failure")

        monkeypatch.setattr(guest, "_fsync_dir", fail_fsync)
        with pytest.raises(OSError, match="synthetic dir fsync failure"):
            await files.complete(guid, len(data))
        assert files.db.execute("SELECT state FROM downloads WHERE guid=?", (guid,)).fetchone()["state"] == "pending"

        class OneMessageSocket:
            async def __aiter__(self):
                yield SimpleNamespace(
                    type=SimpleNamespace(name="TEXT"),
                    data=json.dumps({
                        "method": "Browser.downloadProgress",
                        "params": {"guid": guid, "state": "completed", "receivedBytes": len(data), "totalBytes": len(data)},
                    }),
                )

        files.socket = OneMessageSocket()
        await files.listen()
        assert files.faulted is True
        files.socket = None
        await files.close()

        # 2. Cancellation during async dir-fsync discards the download and propagates CancelledError.
        files2 = guest.Files(tmp_path / "fsync-cancel", "b" * 32)
        guid2 = str(uuid4())
        data2 = b"dir-fsync-cancel"
        files2.begin_download({"guid": guid2, "suggestedFilename": "cancel.bin"})
        target2 = files2.downloads / guid2
        target2.write_bytes(data2)
        entered = threading.Event()
        release = threading.Event()

        def slow_fsync(path):
            entered.set()
            release.wait(5)

        monkeypatch.setattr(guest, "_fsync_dir", slow_fsync)
        task = asyncio.create_task(files2.complete(guid2, len(data2)))
        try:
            for _ in range(100):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert files2.db.execute("SELECT state FROM downloads WHERE guid=?", (guid2,)).fetchone()["state"] == "cancelled"
            assert not target2.exists()
        finally:
            release.set()
            await files2.close()

    asyncio.run(scenario())
