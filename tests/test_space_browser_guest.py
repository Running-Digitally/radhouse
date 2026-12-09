"""Exercise authority and recovery without installing a browser on the test host."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("space_guest_test", ROOT / "runtime/selkies/space_guest.py")
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)
p = guest.protocol
TOKEN = "a" * 43
VIEWER = "b" * 43
IDENTITY = "a" * 32


class Process:
    def __init__(self):
        self.alive = True

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive = False

    def wait(self, timeout):
        assert not self.alive
        return 0


class Fixture(guest.Guest):
    async def start(self, identity):
        if self.database.execute("SELECT 1 FROM launches WHERE id=? OR state!='retired'", (identity,)).fetchone():
            raise p.Rejected("previous_browser_unresolved")
        self.launch_id = identity
        self.record(identity, "running")
        self.child = Process()
        self.events = []
        self.boundary = SimpleNamespace(_blocked=False)
        self.started_at = time.monotonic()
        self.grants = p.GrantFence()
        self.faulted = False
        return self.status()

    async def drain(self):
        # No current holder is allowed to inject while authority is changing.
        self.events.append(("drain", self.boundary._blocked, self.grants.freeze_id))

    async def update_sessions(self):
        self.events.append(("publish", self.grants.input_token))


def make(tmp_path):
    return Fixture(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)


async def call(service, op, *, identity=IDENTITY, sequence=None, **body):
    value = p.request({"schema": p.SCHEMA, "launch_id": identity,
        "request_id": "f" * 32, "sequence": sequence or service.sequence + 1, "op": op, "body": body})
    return await service.execute(value)


async def publish(service, holder=TOKEN, ttl=3, not_after=None):
    table = {holder: {"role": "viewer", "slot": None, "mk_control": True}}
    return await call(service, "publish", table=table, ttl=ttl,
        not_after=not_after or time.time() + ttl)


def test_lost_stop_reply_reconciles_without_retiring_new_browser(tmp_path):
    async def scenario():
        service = make(tmp_path)
        await call(service, "start")
        await call(service, "stop")  # Caller loses this response.
        newer = "b" * 32
        await call(service, "start", identity=newer)
        assert (await call(service, "status"))["state"] == "retired"
        assert (await call(service, "stop"))["state"] == "retired"
        assert service.launch_id == newer and service.running()
        with pytest.raises(p.Rejected):
            await publish(service)
        with pytest.raises(p.Rejected):
            await call(service, "start")
        await call(service, "stop", identity=newer)
        with pytest.raises(p.Rejected, match="previous_browser_unresolved"):
            await call(service, "start")
    asyncio.run(scenario())


def test_reordered_and_wrong_generation_commands_have_no_effect(tmp_path):
    async def scenario():
        service = make(tmp_path)
        await call(service, "start")
        await publish(service)
        events = list(service.events)
        for kwargs in ({"sequence": 1}, {"identity": "b" * 32}):
            with pytest.raises(p.Rejected, match="stale_browser_request"):
                await call(service, "freeze", **kwargs)
        assert service.grants.allowed(TOKEN) and service.events == events
    asyncio.run(scenario())


def test_delayed_publication_cannot_extend_controller_deadline(tmp_path):
    async def scenario():
        service = make(tmp_path)
        await call(service, "start")
        with pytest.raises(p.Rejected, match="invalid_grant_duration"):
            await publish(service, not_after=time.time() - .1)
        assert not service.grants.allowed(TOKEN)
        await publish(service, not_after=time.time() + .05)
        await asyncio.sleep(.07)
        assert not service.grants.allowed(TOKEN)
        with pytest.raises(p.Rejected, match="grant_expired"):
            await publish(service)
    asyncio.run(scenario())


def test_freeze_and_holder_rotation_drain_before_input_authority(tmp_path):
    async def scenario():
        service = make(tmp_path)
        await call(service, "start")
        await publish(service)
        assert service.events[:2] == [("drain", True, None), ("publish", TOKEN)]
        frozen = await call(service, "freeze")
        assert not service.grants.allowed(TOKEN)
        await publish(service, VIEWER)
        assert not service.grants.allowed(VIEWER)
        with pytest.raises(p.Rejected):
            await call(service, "thaw", freeze_id="c" * 32)
        await call(service, "thaw", freeze_id=frozen["freeze_id"])
        assert service.grants.allowed(VIEWER) and not service.grants.allowed(TOKEN)
    asyncio.run(scenario())


def test_expired_control_closes_existing_transports(tmp_path):
    async def scenario():
        service = make(tmp_path)
        await call(service, "start")
        closed = []
        class Pipe:
            async def close(self, code):
                closed.append(code)
        service.pipes.add(Pipe())
        now = [0.0]
        service.grants.clock = lambda: now[0]
        await publish(service)
        now[0] = service.grants.deadline
        await asyncio.wait_for(service.watch(), 1)
        assert service.faulted and closed == [1008]
        assert not service.grants.allowed(TOKEN)
    asyncio.run(scenario())


def test_failed_stream_shutdown_still_terminates_browser_but_keeps_reservation(tmp_path):
    async def scenario():
        service = make(tmp_path)
        await call(service, "start")
        process = service.child
        class Server:
            async def stop_server(self):
                raise RuntimeError("synthetic_failure")
        service.server = Server()
        with pytest.raises(p.Uncertain, match="retirement_unconfirmed"):
            await call(service, "stop")
        assert process.poll() == 0 and service.launch_id == IDENTITY
        assert service.database.execute("SELECT state FROM launches").fetchone() == ("running",)
        service.server = None
        assert (await call(service, "stop"))["state"] == "retired"
    asyncio.run(scenario())


def test_service_restart_does_not_assume_old_process_retired(tmp_path):
    async def scenario():
        original = make(tmp_path)
        await call(original, "start")
        restarted = make(tmp_path)
        with pytest.raises(p.Rejected, match="previous_browser_unresolved"):
            await call(restarted, "start", identity="c" * 32)
    asyncio.run(scenario())


def test_http_authentication_and_closed_operation_surface(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer
    async def scenario():
        service = make(tmp_path)
        async with TestClient(TestServer(service.application())) as client:
            envelope = {"schema": p.SCHEMA, "launch_id": IDENTITY, "request_id": "b" * 32,
                "sequence": 1, "op": "start", "body": {}}
            assert (await client.post("/v1/request", json=envelope)).status == 401
            headers = {"X-Radhouse-Browser-Service": "s" * 43}
            for operation in ("exec", "read_file", [], {"command": "id"}):
                response = await client.post("/v1/request", headers=headers, json={**envelope, "op": operation})
                assert response.status == 400
            assert not service.running()
            response = await client.post("/v1/request", headers=headers, json=envelope)
            assert response.status == 200
            data = await response.json()
            assert all(data[k] == envelope[k] for k in ("launch_id", "request_id", "sequence"))
            assert (await client.get("/v1/cdp", headers={**headers, "X-Radhouse-Browser-Launch": "c" * 32})).status == 409
            assert (await client.post("/v1/exec", headers=headers)).status != 200
    asyncio.run(scenario())


def test_initial_session_publication_precedes_input_handler_initialization():
    async def scenario():
        service = guest.Guest.__new__(guest.Guest)
        service.sessions = SimpleNamespace()
        service.grants = p.GrantFence()
        service.boundary = SimpleNamespace(handler=None)
        service.data = SimpleNamespace(config_gate=asyncio.Event())
        reconciled = []
        async def reconcile():
            reconciled.append(True)
        service.reconcile_clients = reconcile
        await service.update_sessions()
        assert service.sessions.user_tokens == {} and service.sessions.active_mk_token is None
        assert service.data.config_gate.is_set() and reconciled
    asyncio.run(scenario())


class RetainedProfileGuest(guest.Guest):
    """Uses real DW-3 profile locking/epoch/persistence without spawning Xvfb/Chrome."""
    def launch_display_and_chrome(self):
        profile = self.profile_dir or self.chrome_profile_dir(self.profile_id)
        guest.clean_stale_singleton_artifacts(profile, processes_gone=True)
        guest.sandbox.seed_profile_preferences(profile)
        (self.directory / "Xauthority").write_text("ephemeral-xauth")
        (profile / "DevToolsActivePort").write_text("9222\n/devtools/browser/" + "a" * 36 + "\n")
        self.child = Process()
        self.endpoint = "http://127.0.0.1:9222"
        self.browser_path = "/devtools/browser/" + "a" * 36
        self.proof = {"enabled": True, "proof_level": "pid_namespace_and_bpf", "renderer_count": 1}

    async def start_files(self):
        self.files = None

    async def start_stream(self):
        self.boundary = SimpleNamespace(_blocked=False)
        self.permissions = {}

    async def update_sessions(self):
        return

    async def drain(self):
        return


def test_dw3_profile_persists_across_close_and_reopen_while_scratch_is_cleaned(tmp_path):
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        first = await call(service, "start", identity="1" * 32)
        assert first["profile_id"] == "default" and first["profile_epoch"] == 1
        chrome_profile = service.chrome_profile_dir("default")
        assert (chrome_profile / "Default" / "Preferences").is_file()
        cookie_marker = chrome_profile / "Default" / "Cookies"
        cookie_marker.write_text("synthetic-retained-session")
        # Ephemeral scratch exists during launch.
        assert (service.state / ("1" * 32) / "Xauthority").is_file()
        stopped = await call(service, "stop", identity="1" * 32)
        assert stopped["state"] == "retired" and stopped["profile_retained"] is True
        # Launch scratch is gone; retained chrome-profile survives; DevToolsActivePort cleaned.
        assert not (service.state / ("1" * 32)).exists()
        assert cookie_marker.read_text() == "synthetic-retained-session"
        assert not (chrome_profile / "DevToolsActivePort").exists()
        # Reopen with new launch_id retains profile and advances lease epoch.
        second = await call(service, "start", identity="2" * 32, sequence=1)
        assert second["profile_epoch"] == 2
        assert cookie_marker.read_text() == "synthetic-retained-session"
        await call(service, "stop", identity="2" * 32)
    asyncio.run(scenario())


def test_profile_lock_prevents_concurrent_start_checkpoint_and_reset(tmp_path):
    import fcntl, os
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        lock_path = service.profile_root("default") / "profile.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(p.Rejected, match="browser_profile_locked"):
                await call(service, "start", identity="3" * 32)
            with pytest.raises(p.Rejected, match="browser_profile_locked"):
                await call(service, "checkpoint", identity="3" * 32, sequence=2)
            with pytest.raises(p.Rejected, match="browser_profile_locked"):
                await call(service, "reset_profile", identity="3" * 32, sequence=3)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
    asyncio.run(scenario())


def test_quiesced_checkpoint_prunes_caches_and_retains_two_generations(tmp_path):
    import json, tarfile
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        await call(service, "start", identity="4" * 32)
        # Running browser must refuse both checkpoint and reset_profile.
        with pytest.raises(p.Rejected, match="browser_running_checkpoint_refused"):
            await call(service, "checkpoint", identity="4" * 32)
        with pytest.raises(p.Rejected, match="browser_running_reset_refused"):
            await call(service, "reset_profile", identity="4" * 32)
        chrome_profile = service.chrome_profile_dir("default")
        (chrome_profile / "Default" / "Cookies").write_text("keep-cookies")
        for cache_rel in ("Cache", "Code Cache", "GPUCache", "ShaderCache", "Crashpad", "Default/Cache", "Default/Code Cache"):
            cache_dir = chrome_profile / cache_rel
            cache_dir.mkdir(parents=True, exist_ok=True)
            (cache_dir / "junk.bin").write_bytes(b"transient")
        await call(service, "stop", identity="4" * 32)
        # Create 3 quiesced checkpoints; only gen 3 (current) + gen 2 (previous) survive.
        receipts = []
        for idx in range(1, 4):
            (chrome_profile / "Default" / "Cookies").write_text(f"keep-cookies-{idx}")
            receipts.append(await call(service, "checkpoint", identity="4" * 32, sequence=idx + 10))
        assert receipts[0]["generation"] == 1 and receipts[0]["retained_generations"] == [1]
        assert receipts[2]["generation"] == 3 and receipts[2]["retained_generations"] == [3, 2]
        checkpoints_dir = service.profile_root("default") / "checkpoints"
        assert not (checkpoints_dir / "gen-000001.tar.gz").exists()
        assert (checkpoints_dir / "gen-000002.tar.gz").is_file()
        assert (checkpoints_dir / "gen-000003.tar.gz").is_file()
        manifest = json.loads((checkpoints_dir / "manifest.json").read_text())
        assert manifest["current"]["generation"] == 3
        assert manifest["previous"]["generation"] == 2
        assert manifest["current"]["sha256"] == receipts[2]["sha256"]
        with tarfile.open(checkpoints_dir / "gen-000003.tar.gz", "r:gz") as archive:
            names = archive.getnames()
        assert "chrome-profile/Default/Cookies" in names
        assert not any("Cache" in name or "Crashpad" in name for name in names)
        # Explicit reset_profile wipes cookies and checkpoints while reseeding hardened Preferences.
        reset = await call(service, "reset_profile", identity="4" * 32, sequence=99)
        assert reset["state"] == "reset" and reset["vault_preserved"] is True and reset["profile_epoch"] == 2
        assert not (chrome_profile / "Default" / "Cookies").exists()
        assert not checkpoints_dir.exists()
        prefs = json.loads((chrome_profile / "Default" / "Preferences").read_text())
        assert prefs["credentials_enable_service"] is False
        assert prefs["profile"]["password_manager_enabled"] is False
    asyncio.run(scenario())


def test_stale_singleton_cleanup_refuses_running_chrome_in_proc(tmp_path):
    profile = tmp_path / "chrome-profile"
    profile.mkdir(mode=0o700)
    (profile / "SingletonLock").symlink_to("host-12345")
    (profile / "SingletonSocket").symlink_to("/tmp/fake-sock")
    (profile / "SingletonCookie").symlink_to("99999")
    (profile / "DevToolsActivePort").write_text("9222\n/devtools/browser/" + "a" * 36 + "\n")
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    (proc / "4242" / "cmdline").write_bytes(b"/usr/bin/chromium\x00--user-data-dir=" + str(profile).encode() + b"\x00")
    with pytest.raises(p.Rejected, match="browser_processes_remain"):
        guest.clean_stale_singleton_artifacts(profile, processes_gone=False, proc=proc)
    assert (profile / "SingletonLock").is_symlink()
    # Once Chrome exits from /proc, only the stale lock entries are unlinked.
    (proc / "4242" / "cmdline").write_bytes(b"/bin/sleep\x0010\x00")
    (profile / "KeepMe").write_text("retained")
    cleaned = guest.clean_stale_singleton_artifacts(profile, processes_gone=False, proc=proc)
    assert set(cleaned) == set(guest.STALE_CHROMIUM_LOCKS)
    assert (profile / "KeepMe").read_text() == "retained"


def test_nul_delimited_cmdline_matching_and_linux_missing_proc_fail_closed(tmp_path, monkeypatch):
    profile = tmp_path / "chrome-profile"
    profile.mkdir(mode=0o700)
    proc = tmp_path / "proc"
    (proc / "5151").mkdir(parents=True)
    # Prefix-only match (--user-data-dir=<profile>-other) must NOT falsely match.
    (proc / "5151" / "cmdline").write_bytes(
        b"/usr/bin/chromium\x00--user-data-dir=" + str(profile).encode() + b"-other\x00"
    )
    assert guest.has_running_chrome_processes(profile, proc=proc) is False
    # Exact separate-argument form (--user-data-dir <profile>) MUST match.
    (proc / "5151" / "cmdline").write_bytes(
        b"/usr/bin/chromium\x00--user-data-dir\x00" + str(profile).encode() + b"\x00"
    )
    assert guest.has_running_chrome_processes(profile, proc=proc) is True
    # Missing /proc on Linux must fail closed rather than assuming no Chrome is running.
    monkeypatch.setattr(guest.sys, "platform", "linux")
    with pytest.raises(p.Uncertain, match="chrome_process_check_unavailable"):
        guest.has_running_chrome_processes(profile, proc=tmp_path / "missing-proc")


def test_reconcile_on_boot_recovers_stale_launches_leases_and_refuses_live_chrome(tmp_path):
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        await call(service, "start", identity="6" * 32)
        chrome_profile = service.chrome_profile_dir("default")
        (chrome_profile / "Default" / "Cookies").write_text("retained-cookie")
        (chrome_profile / "Default" / "Login Data").write_bytes(b"sqlite-passwords")
        (chrome_profile / "SingletonLock").symlink_to("stale-host-99")
        # Simulate unclean container restart without calling stop().
        service.release_profile_lock()
        restarted = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        # Without reconcile_on_boot, startup remains fail-closed.
        with pytest.raises(p.Rejected, match="previous_browser_unresolved"):
            await call(restarted, "start", identity="7" * 32)
        # If /proc shows a live Chrome process using that profile, reconcile_on_boot refuses.
        proc = tmp_path / "proc"
        (proc / "9999").mkdir(parents=True)
        (proc / "9999" / "cmdline").write_bytes(b"/usr/bin/chromium\x00--user-data-dir=" + str(chrome_profile).encode() + b"\x00")
        with pytest.raises(p.Rejected, match="browser_processes_remain"):
            restarted.reconcile_on_boot(proc=proc)
        # Once Chrome is gone, reconcile_on_boot retires stale launches, resets leases, cleans locks & Login Data.
        (proc / "9999" / "cmdline").write_bytes(b"/bin/sleep\x001\x00")
        receipt = restarted.reconcile_on_boot(proc=proc)
        assert receipt["retired_launches"] == 1
        assert receipt["released_leases"] == 1
        assert receipt["cleaned_profile_locks"] >= 2
        assert not (restarted.state / ("6" * 32)).exists()
        assert not (chrome_profile / "SingletonLock").is_symlink()
        assert not (chrome_profile / "Default" / "Login Data").exists()
        assert (chrome_profile / "Default" / "Cookies").read_text() == "retained-cookie"
        # Fresh launch succeeds cleanly after boot reconciliation.
        started = await call(restarted, "start", identity="7" * 32)
        assert started["state"] == "running"
        await call(restarted, "stop", identity="7" * 32)
    asyncio.run(scenario())


def test_start_failure_rolls_back_lock_lease_and_marks_failed(tmp_path):
    async def scenario():
        class FailingStartGuest(RetainedProfileGuest):
            fail_launch = True
            def launch_display_and_chrome(self):
                if self.fail_launch:
                    raise RuntimeError("synthetic_launch_crash")
                return super().launch_display_and_chrome()

        service = FailingStartGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        # Failure during launch_display_and_chrome rolls back lock, lease, scratch, and marks launch 'failed'.
        with pytest.raises(RuntimeError, match="synthetic_launch_crash"):
            await call(service, "start", identity="8" * 32)
        assert service.launch_id is None
        assert service._profile_lock_fd is None
        assert not (service.state / ("8" * 32)).exists()
        assert service.database.execute("SELECT state FROM launches WHERE id=?", ("8" * 32,)).fetchone() == ("failed",)
        assert service.database.execute("SELECT state, launch_id FROM profile_leases WHERE profile_id='default'").fetchone() == ("idle", None)
        # Failed launch identity cannot be reused, but a fresh launch and checkpoint succeed immediately.
        with pytest.raises(p.Rejected, match="previous_browser_unresolved"):
            await call(service, "start", identity="8" * 32)
        ckpt = await call(service, "checkpoint", identity="8" * 32, sequence=2)
        assert ckpt["state"] == "checkpointed"
        service.fail_launch = False
        started = await call(service, "start", identity="9" * 32, sequence=1)
        assert started["state"] == "running"
        await call(service, "stop", identity="9" * 32)
    asyncio.run(scenario())


def test_start_failure_before_record_rolls_back_lock_and_lease(tmp_path):
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        root = service.profile_root("default")
        outside = tmp_path / "outside-dir"
        outside.mkdir(mode=0o700)
        (root / "chrome-profile").symlink_to(outside)
        with pytest.raises(RuntimeError, match="private_profile_required"):
            await call(service, "start", identity="e" * 32)
        assert service.launch_id is None
        assert service._profile_lock_fd is None
        assert service.database.execute("SELECT state, launch_id FROM profile_leases WHERE profile_id='default'").fetchone() == ("idle", None)
        # Lock must be released so acquiring it again succeeds immediately.
        fd = service.acquire_profile_lock("default")
        service.release_profile_lock(fd)
    asyncio.run(scenario())


def test_stop_reaps_entire_process_group_including_descendants(tmp_path):
    import os, subprocess
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        pid_file = tmp_path / "grandchild.pid"
        script = (
            "import pathlib, subprocess, sys, time; "
            f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
            "time.sleep(60)"
        )
        proc = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
        for _ in range(100):
            if pid_file.is_file() and pid_file.read_text().strip().isdigit():
                break
            await asyncio.sleep(0.05)
        grandchild_pid = int(pid_file.read_text().strip())
        service.child = proc
        service._process_groups.add(proc.pid)
        service.launch_id = "d" * 32
        service.record("d" * 32, "running")
        service.boundary = SimpleNamespace(_blocked=False)
        try:
            stopped = await service.stop()
            assert stopped["state"] == "retired"
            # Both leader and grandchild in the process group must be gone.
            for pid in (proc.pid, grandchild_pid):
                with pytest.raises(ProcessLookupError):
                    os.kill(pid, 0)
        finally:
            for pid in (proc.pid, grandchild_pid):
                try:
                    os.kill(pid, 9)
                except ProcessLookupError:
                    pass
    asyncio.run(scenario())


def test_checkpoint_purges_login_data_and_prune_refuses_symlinks(tmp_path):
    import tarfile
    async def scenario():
        service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
        await call(service, "start", identity="a1" * 16)
        chrome_profile = service.chrome_profile_dir("default")
        (chrome_profile / "Default" / "Cookies").write_text("keep-me")
        (chrome_profile / "Default" / "Login Data").write_bytes(b"secret-sqlite")
        (chrome_profile / "Default" / "Login Data-wal").write_bytes(b"secret-wal")
        await call(service, "stop", identity="a1" * 16)
        ckpt = await call(service, "checkpoint", identity="a1" * 16, sequence=2)
        assert not (chrome_profile / "Default" / "Login Data").exists()
        assert not (chrome_profile / "Default" / "Login Data-wal").exists()
        archive_path = service.profile_root("default") / "checkpoints" / ckpt["file"]
        with tarfile.open(archive_path, "r:gz") as archive:
            names = archive.getnames()
        assert "chrome-profile/Default/Cookies" in names
        assert not any("Login Data" in name for name in names)
        # Symlinked cache dir must fail closed in prune_transient_caches.
        outside = tmp_path / "outside-cache"
        outside.mkdir(mode=0o700)
        (chrome_profile / "Cache").symlink_to(outside)
        with pytest.raises(RuntimeError, match="private_profile_required"):
            guest.prune_transient_caches(chrome_profile)
        assert outside.exists()
        (chrome_profile / "Cache").unlink()
        # Symlinked Default dir must also fail closed in prune_transient_caches.
        import shutil
        shutil.rmtree(chrome_profile / "Default")
        (chrome_profile / "Default").symlink_to(outside)
        with pytest.raises(RuntimeError, match="private_profile_required"):
            guest.prune_transient_caches(chrome_profile)
    asyncio.run(scenario())


def test_wipe_profile_files_deletes_checkpoints_before_chrome_profile_and_refuses_symlinks(tmp_path, monkeypatch):
    service = RetainedProfileGuest(tmp_path / "guest", "http://192.0.2.1:3128", "s" * 43)
    chrome_profile = service.chrome_profile_dir("default")
    (chrome_profile / "Default").mkdir(mode=0o700, exist_ok=True)
    (chrome_profile / "Default" / "Cookies").write_text("cookie")
    checkpoints = service.profile_root("default") / "checkpoints"
    checkpoints.mkdir(mode=0o700)
    (checkpoints / "gen-000001.tar.gz").write_bytes(b"backup")
    deleted = []
    real_rmtree = guest.shutil.rmtree
    def tracking_rmtree(path, *args, **kwargs):
        deleted.append(Path(path).name)
        return real_rmtree(path, *args, **kwargs)
    monkeypatch.setattr(guest.shutil, "rmtree", tracking_rmtree)
    service._wipe_profile_files("default")
    assert deleted == ["checkpoints", "chrome-profile"]
    # Symlinked checkpoints dir must fail closed BEFORE deleting chrome-profile.
    outside = tmp_path / "outside-ckpt"
    outside.mkdir(mode=0o700)
    (chrome_profile / "Default" / "Cookies").write_text("still-here")
    checkpoints.symlink_to(outside)
    with pytest.raises(RuntimeError, match="private_profile_required"):
        service._wipe_profile_files("default")
    assert (chrome_profile / "Default" / "Cookies").read_text() == "still-here"
    assert outside.exists()
