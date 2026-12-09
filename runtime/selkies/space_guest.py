"""Private browser execution service inside one SPACE microVM.

No model, shell, file, vault or SPACE management API. The external Radhouse
controller supplies short-lived execution grants; guest input checks them at
injection, and loss of renewal retires every transport capability.
"""
import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import hmac
import importlib.util
import json
import logging
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).parent
DISABLED_SETTING = "false|locked"
STREAM_SOCKET = "stream.sock"
DEFAULT_PROFILE_ID = "default"
DEFAULT_SELKIES_WEB_ROOT = "/opt/selkies-web"
STALE_CHROMIUM_LOCKS = ("SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort")
PRUNE_CACHE_DIRS = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "ShaderCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "Crashpad",
    "BrowserMetrics",
)
PRUNE_DEFAULT_SUBDIRS = (
    "Service Worker/CacheStorage",
    "Service Worker/ScriptCache",
)
CHECKPOINT_SCHEMA = "radhouse.browser-profile-checkpoints.v1"


def selkies_web_root():
    return os.environ.get("RADHOUSE_SELKIES_WEB_ROOT") or os.environ.get("SELKIES_WEB_ROOT") or DEFAULT_SELKIES_WEB_ROOT


def _require_private_dir(path, *, error="private_state_required"):
    info = path.lstat()
    if path.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(error)


def _require_private_file(path, *, error="private_state_required"):
    info = path.lstat()
    if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(error)


def _safe_archive_member(name):
    path = PurePosixPath(name)
    return bool(name) and not path.is_absolute() and ".." not in path.parts and str(path) == name


def _sha256_file(path):
    with path.open("rb") as stream_file:
        return hashlib.file_digest(stream_file, "sha256").hexdigest()


def _fsync_dir(path):
    dfd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _write_private_json(path, value):
    temporary = path.with_name(f"{path.name}.tmp.{secrets.token_hex(8)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream_file:
            os.fchmod(stream_file.fileno(), 0o600)
            json.dump(value, stream_file, indent=2, sort_keys=True)
            stream_file.write("\n")
            stream_file.flush()
            os.fsync(stream_file.fileno())
        os.replace(temporary, path)
        _fsync_dir(path.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def has_running_chrome_processes(profile_path, proc=Path("/proc")):
    """Return True if any live process owned by this UID uses profile_path."""
    if not proc.is_dir():
        if sys.platform.startswith("linux"):
            raise protocol.Uncertain("chrome_process_check_unavailable")
        return False
    target = os.fsencode(str(Path(profile_path)))
    marker = b"--user-data-dir=" + target
    uid = os.getuid()
    for entry in proc.glob("[0-9]*"):
        try:
            if entry.stat().st_uid != uid:
                continue
            raw = (entry / "cmdline").read_bytes()
            argv = [arg for arg in raw.split(b"\x00") if arg]
            if marker in argv:
                return True
            for idx in range(len(argv) - 1):
                if argv[idx] == b"--user-data-dir" and argv[idx + 1] == target:
                    return True
        except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
            continue
    return False


def clean_stale_singleton_artifacts(chrome_profile, *, processes_gone=False, proc=Path("/proc")):
    """Unlink stale Chromium Singleton* and DevToolsActivePort entries only after confirming exit."""
    chrome_profile = Path(chrome_profile)
    _require_private_dir(chrome_profile, error="private_profile_required")
    if not processes_gone:
        if not proc.is_dir():
            raise protocol.Uncertain("chrome_process_check_unavailable")
        if has_running_chrome_processes(chrome_profile, proc=proc):
            raise protocol.Rejected("browser_processes_remain")
    cleaned = []
    for name in STALE_CHROMIUM_LOCKS:
        artifact = chrome_profile / name
        if artifact.exists() or artifact.is_symlink():
            artifact.unlink(missing_ok=True)
            cleaned.append(name)
    return cleaned


def _require_owned_dir_no_symlink(path, *, error="private_profile_required"):
    info = path.lstat()
    if path.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError(error)


def prune_transient_caches(chrome_profile):
    """Remove transient Chromium caches prior to a quiesced checkpoint."""
    chrome_profile = Path(chrome_profile)
    _require_private_dir(chrome_profile, error="private_profile_required")
    pruned = []
    targets = [chrome_profile / name for name in PRUNE_CACHE_DIRS]
    default_dir = chrome_profile / "Default"
    if default_dir.exists() or default_dir.is_symlink():
        _require_private_dir(default_dir, error="private_profile_required")
        targets.extend(default_dir / name for name in PRUNE_CACHE_DIRS)
        for rel in PRUNE_DEFAULT_SUBDIRS:
            rel_path = Path(rel)
            current = default_dir
            skip = False
            for part in rel_path.parts[:-1]:
                current = current / part
                if current.exists() or current.is_symlink():
                    _require_owned_dir_no_symlink(current, error="private_profile_required")
                else:
                    skip = True
                    break
            if not skip:
                targets.append(default_dir / rel_path)
    for target in targets:
        if target.is_symlink():
            raise RuntimeError("private_profile_required")
        if not target.exists():
            continue
        _require_owned_dir_no_symlink(target, error="private_profile_required")
        shutil.rmtree(target)
        pruned.append(str(target.relative_to(chrome_profile)))
    return pruned


def load(name, path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


file_bridge = load("radhouse_browser_files", HERE / "browser_files.py")
protocol = load("radhouse_space_protocol", HERE / "space_protocol.py")
stream = load("radhouse_guest_input", HERE / "control.py")
sandbox = load("radhouse_guest_sandbox", HERE / "sandbox.py")
resources = load("radhouse_guest_resources", HERE / "resources.py")


class InputBoundary(stream.StreamingControl):
    def authorized(self, capability):
        return not self._blocked and self.grants.allowed(capability)


class Guest:
    def __init__(self, state, proxy, credential):
        if os.geteuid() == 0:
            raise RuntimeError("non_root_service_required")
        protocol.token(credential)
        parsed = urlsplit(proxy)
        if (parsed.scheme != "http" or not parsed.hostname or not parsed.port
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment):
            raise RuntimeError("fixed_public_proxy_required")
        self.state = Path(state)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.state.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RuntimeError("private_state_required")
        self.proxy, self.credential = proxy, credential
        self.profiles_dir = self.state / "profiles"
        self.profiles_dir.mkdir(mode=0o700, exist_ok=True)
        _require_private_dir(self.profiles_dir)
        db_path = self.state / "launches.sqlite3"
        fd = os.open(db_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            db_info = os.fstat(fd)
            if not stat.S_ISREG(db_info.st_mode) or db_info.st_uid != os.getuid() or db_info.st_mode & 0o077:
                raise RuntimeError("private_state_required")
        finally:
            os.close(fd)
        self.database = sqlite3.connect(db_path)
        self.database.execute("CREATE TABLE IF NOT EXISTS launches (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
        self.database.execute("""CREATE TABLE IF NOT EXISTS profile_leases (
            profile_id TEXT PRIMARY KEY,
            epoch INTEGER NOT NULL DEFAULT 0,
            launch_id TEXT,
            state TEXT NOT NULL DEFAULT 'idle'
        )""")
        self.database.commit()
        # A service restart is not permission to silently adopt or replace a
        # previously active browser. Its recorded identity must be retired first.
        self.launch_id = None
        self.profile_id = DEFAULT_PROFILE_ID
        self.profile_epoch = 0
        self.profile_dir = None
        self.directory = None
        self._profile_lock_fd = None
        self._process_groups = set()
        self.sequence = 0
        self.command_lock = asyncio.Lock()
        self.grants = protocol.GrantFence()
        self.child = self.display = self.server = self.data = self.boundary = None
        self.endpoint = None
        self.proof = None
        self.watcher = None
        self.pipes = set()
        self.faulted = False
        self.started_at = None
        self.files = None
        self.file_sweeps = {}

    def profile_root(self, profile_id=DEFAULT_PROFILE_ID):
        profile_id = protocol.profile_identifier(profile_id)
        _require_private_dir(self.profiles_dir)
        root = self.profiles_dir / profile_id
        root.mkdir(mode=0o700, exist_ok=True)
        _require_private_dir(root, error="private_profile_required")
        return root

    def chrome_profile_dir(self, profile_id=DEFAULT_PROFILE_ID):
        root = self.profile_root(profile_id)
        profile = root / "chrome-profile"
        profile.mkdir(mode=0o700, exist_ok=True)
        _require_private_dir(profile, error="private_profile_required")
        return profile

    def acquire_profile_lock(self, profile_id=DEFAULT_PROFILE_ID):
        lock_path = self.profile_root(profile_id) / "profile.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise RuntimeError("private_profile_required")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise protocol.Rejected("browser_profile_locked") from None
        except BaseException:
            os.close(fd)
            raise
        return fd

    def release_profile_lock(self, fd=None):
        if fd is None:
            fd = self._profile_lock_fd
            self._profile_lock_fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def claim_profile_epoch(self, profile_id, launch_id):
        profile_id = protocol.profile_identifier(profile_id)
        with self.database:
            row = self.database.execute(
                "SELECT epoch, state FROM profile_leases WHERE profile_id=?", (profile_id,)
            ).fetchone()
            if row is not None and row[1] != "idle":
                raise protocol.Rejected("previous_browser_unresolved")
            epoch = (row[0] if row is not None else 0) + 1
            self.database.execute(
                """INSERT INTO profile_leases(profile_id, epoch, launch_id, state) VALUES (?, ?, ?, 'active')
                   ON CONFLICT(profile_id) DO UPDATE SET epoch=excluded.epoch, launch_id=excluded.launch_id, state='active'""",
                (profile_id, epoch, launch_id),
            )
        return epoch

    def release_profile_epoch(self, profile_id):
        with self.database:
            self.database.execute(
                "UPDATE profile_leases SET state='idle', launch_id=NULL WHERE profile_id=?",
                (profile_id,),
            )

    def record(self, identity, state):
        self.database.execute("INSERT INTO launches VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET state=excluded.state", (identity, state))
        self.database.commit()

    def running(self):
        return self.child is not None and self.child.poll() is None

    def status(self):
        connected = []
        if self.data is not None:
            connected = list({p.get("token") for p in self.permissions.values() if p.get("token")})
        state = "unavailable" if self.launch_id else "retired"
        if self.running():
            state = "running"
        return {"state": state, "connected": connected,
                "faulted": self.faulted}

    def reconcile_on_boot(self, *, proc=Path("/proc")):
        """Reconcile stale launches/leases after an unclean container restart."""
        _require_private_dir(self.state)
        _require_private_dir(self.profiles_dir)
        cleaned_locks = 0
        for entry in sorted(self.profiles_dir.iterdir()):
            profile_id = protocol.profile_identifier(entry.name)
            _require_private_dir(entry, error="private_profile_required")
            lock_fd = self.acquire_profile_lock(profile_id)
            try:
                chrome_profile = entry / "chrome-profile"
                if chrome_profile.exists() or chrome_profile.is_symlink():
                    _require_private_dir(chrome_profile, error="private_profile_required")
                    check_proc = proc.is_dir() or sys.platform.startswith("linux")
                    cleaned = clean_stale_singleton_artifacts(
                        chrome_profile,
                        processes_gone=not check_proc,
                        proc=proc,
                    )
                    cleaned_locks += len(cleaned)
                    sandbox.purge_login_data(chrome_profile)
            finally:
                self.release_profile_lock(lock_fd)
        rows = self.database.execute("SELECT id, state FROM launches").fetchall()
        for identity, _ in rows:
            protocol.identifier(identity)
            directory = self.state / identity
            if directory.exists() or directory.is_symlink():
                info = directory.lstat()
                if directory.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    raise RuntimeError("private_browser_generation_required")
                shutil.rmtree(directory)
        with self.database:
            retired_launches = self.database.execute(
                "UPDATE launches SET state='retired' WHERE state NOT IN ('retired', 'failed')"
            ).rowcount
            released_leases = self.database.execute(
                "UPDATE profile_leases SET state='idle', launch_id=NULL WHERE state!='idle'"
            ).rowcount
        receipt = {
            "browser_boot_reconciled": True,
            "retired_launches": retired_launches,
            "released_leases": released_leases,
            "cleaned_profile_locks": cleaned_locks,
        }
        if retired_launches or released_leases or cleaned_locks:
            logging.getLogger(__name__).info(
                "Browser boot reconciled: retired=%s leases=%s locks=%s",
                retired_launches, released_leases, cleaned_locks,
            )
        return receipt

    async def start(self, identity, *, profile_id=DEFAULT_PROFILE_ID):
        profile_id = protocol.profile_identifier(profile_id)
        if self.launch_id is not None:
            raise protocol.Rejected("browser_already_owned")
        if self.database.execute(
            "SELECT 1 FROM launches WHERE id=? OR state NOT IN ('retired', 'failed')", (identity,)
        ).fetchone():
            raise protocol.Rejected("previous_browser_unresolved")
        lock_fd = self.acquire_profile_lock(profile_id)
        epoch_claimed = False
        recorded = False
        dir_created = False
        try:
            epoch = self.claim_profile_epoch(profile_id, identity)
            epoch_claimed = True
            self._profile_lock_fd = lock_fd
            self.profile_id = profile_id
            self.profile_epoch = epoch
            self.profile_dir = self.chrome_profile_dir(profile_id)
            self.directory = self.state / identity
            self.directory.mkdir(mode=0o700)
            dir_created = True
            self.launch_id = identity
            self.record(identity, "starting")
            recorded = True
            self.grants = protocol.GrantFence()
            self.faulted = False
            self.started_at = time.monotonic()
            await asyncio.to_thread(self.launch_display_and_chrome)
            await self.start_files()
            await self.start_stream()
            self.record(identity, "running")
            self.watcher = asyncio.create_task(self.watch())
            return {**self.status(), "browser_path": self.browser_path,
                    "sandbox": self.proof, "public_egress": True,
                    "profile_id": self.profile_id, "profile_epoch": self.profile_epoch}
        except BaseException:
            if recorded:
                await self.stop(terminal_state="failed")
            else:
                if dir_created and self.directory is not None and self.directory.exists() and not self.directory.is_symlink():
                    shutil.rmtree(self.directory)
                if epoch_claimed:
                    self.release_profile_epoch(profile_id)
                self.release_profile_lock(lock_fd if self._profile_lock_fd is None else None)
                self.launch_id = None
                self.profile_dir = None
                self.directory = None
            raise

    async def start_files(self):
        self.files = file_bridge.Files(self.state / "outbox" / self.launch_id, self.launch_id)
        # wait_ready returns the HTTP origin. CDP's browser observer connects
        # to the separate path published by this owned Chrome process.
        await self.files.start(f"ws://127.0.0.1:{urlsplit(self.endpoint).port}{self.browser_path}")

    def launch_display_and_chrome(self):
        display = ":" + str(secrets.randbelow(50000) + 100)
        authority = self.directory / "Xauthority"
        authority.touch(mode=0o600)
        subprocess.run(["/usr/bin/xauth", "-f", str(authority), "add", display, ".", secrets.token_hex(16)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
        home = self.directory / "home"
        home.mkdir(mode=0o700)
        env["HOME"] = str(home)
        env.update(DISPLAY=display, XAUTHORITY=str(authority))
        self.display = subprocess.Popen(["/usr/bin/Xvfb", display, "-screen", "0", sandbox.DISPLAY_GEOMETRY,
            "-nolisten", "tcp", "-auth", str(authority), "-noreset"], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        if isinstance(getattr(self.display, "pid", None), int) and self.display.pid > 0:
            self._process_groups.add(self.display.pid)
        for _ in range(100):
            if self.display.poll() is not None:
                raise RuntimeError("display_unavailable")
            if Path("/tmp/.X11-unix/X" + display[1:]).exists():
                break
            time.sleep(.05)
        else:
            raise RuntimeError("display_unavailable")
        os.environ.update(DISPLAY=display, XAUTHORITY=str(authority))
        profile = self.profile_dir or self.chrome_profile_dir(self.profile_id)
        # Clean stale Chromium singleton artifacts only after confirming no Chrome process remains.
        clean_stale_singleton_artifacts(profile, processes_gone=not sys.platform.startswith("linux"))
        sandbox.seed_profile_preferences(profile)
        sandbox.purge_login_data(profile)
        self.child = subprocess.Popen(sandbox.chrome_arguments(profile, self.proxy,
            start_url="about:blank", public_only=True), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        if isinstance(getattr(self.child, "pid", None), int) and self.child.pid > 0:
            self._process_groups.add(self.child.pid)
        self.endpoint = sandbox.wait_ready(self.child, profile)
        self.browser_path = (profile / "DevToolsActivePort").read_text().splitlines()[1]
        for attempt in range(100):
            try:
                self.proof = sandbox.verify(self.child.pid, require_namespaces=False)
                break
            except RuntimeError:
                if attempt == 99:
                    raise
                time.sleep(.05)

    async def start_stream(self):
        os.environ.update({
            "SELKIES_MASTER_TOKEN": secrets.token_urlsafe(32),
            "SELKIES_MODE": "websockets", "SELKIES_SUBFOLDER": "/chat/browser/stream",
            "SELKIES_WEB_ROOT": selkies_web_root(), "SELKIES_UNIX_SOCKET": str(self.directory / STREAM_SOCKET),
            "SELKIES_JS_SOCKET_PATH": str(self.directory), "SELKIES_WEBCAM_SOCKET_PATH": str(self.directory),
            "SELKIES_ENABLE_BASIC_AUTH": "false", "SELKIES_ENABLE_DUAL_MODE": "false",
            "SELKIES_AUDIO_ENABLED": "false", "SELKIES_ENABLE_RESIZE": "false",
            "SELKIES_GAMEPAD_ENABLED": DISABLED_SETTING, "SELKIES_PRINTING_ENABLED": DISABLED_SETTING,
            "SELKIES_MICROPHONE_ENABLED": DISABLED_SETTING, "SELKIES_WEBCAM_ENABLED": DISABLED_SETTING,
            "SELKIES_SECOND_SCREEN": DISABLED_SETTING, "SELKIES_COMPUTER_USE_BIND": "",
            "SELKIES_MANUAL_WIDTH": str(sandbox.DISPLAY_WIDTH), "SELKIES_MANUAL_HEIGHT": str(sandbox.DISPLAY_HEIGHT),
            "SELKIES_FRAMERATE": "30-30", "SELKIES_ENCODER": "h264enc",
            "SELKIES_ENABLE_CLIPBOARD": "true", "SELKIES_CLIPBOARD_SEAMLESS": "true|locked",
            "SELKIES_ENABLE_BINARY_CLIPBOARD": DISABLED_SETTING, "SELKIES_COMMAND_ENABLED": DISABLED_SETTING,
            "SELKIES_ENABLE_COLLAB": "true|locked", "SELKIES_USE_CPU": "true",
            "SELKIES_WAYLAND": "false", "SELKIES_GPU_ID": "-1", "SELKIES_MAC_CMD_AS_CTRL": "true"})
        os.environ.pop("PIXELFLUX_CU", None)
        from selkies import sessions
        from selkies.settings import settings
        from selkies.stream_server import CentralizedStreamServer
        from selkies.websockets_mode import DataStreamingServer, client_permissions, reconcile_clients
        settings.unix_socket = str(self.directory / STREAM_SOCKET)
        settings.js_socket_path = settings.webcam_socket_path = str(self.directory)
        settings.master_token = os.environ["SELKIES_MASTER_TOKEN"]
        if (settings.enable_collab != (True, True) or settings.command_enabled[0]
                or settings.audio_enabled[0] or settings.enable_resize[0] or settings.wayland[0]
                or settings.microphone_enabled[0] or settings.webcam_enabled[0]
                or settings.second_screen[0] or settings.computer_use_bind):
            raise RuntimeError("stream_settings_unqualified")
        for name in ("input", "ws"):
            logging.getLogger(name).setLevel(logging.CRITICAL)
        self.sessions, self.reconcile_clients, self.permissions = sessions, reconcile_clients, client_permissions

        async def unused(*args):
            raise RuntimeError("controller_operation_not_available_in_guest")

        async def clear_clipboard():
            handler = self.data.input_handler
            display = handler.xdisplay
            none = display.create_resource_object("window", 0)
            selections = [display.intern_atom("CLIPBOARD"), display.intern_atom("PRIMARY")]
            for selection in selections:
                none.set_selection_owner(selection, 0)
            display.sync()
            handler._clipboard_last_bytes = handler._clipboard_self_write = None
            return all(display.get_selection_owner(s) == 0 for s in selections)

        boundary = self.boundary = InputBoundary(None, self.launch_id, fence=unused,
            observe=unused, publish=unused, resume=unused, current=lambda: self.launch_id,
            clear_clipboard=clear_clipboard, sensitive_clear=unused)
        boundary.grants = self.grants

        class Data(DataStreamingServer):
            def initialize(inner):
                super().initialize()
                inner.input_handler.num_gamepads = 0
                boundary.attach(inner.input_handler,
                    lambda cid: next((p.get("token") for ws, p in client_permissions.items() if id(ws) == cid), None))

                async def no_clipboard_monitor():
                    return
                inner.input_handler.start_clipboard = no_clipboard_monitor

        await asyncio.to_thread(settings.resolve_encoder_backends)
        self.server = CentralizedStreamServer(settings)
        self.data = Data(self.server)
        self.server.register_service("websockets", self.data)
        await self.server.switch_to_mode("websockets")
        await self.update_sessions()
        await self.server.start_server()

    async def update_sessions(self):
        self.sessions.user_tokens = self.grants.table
        self.sessions.active_mk_token = self.grants.input_token
        self.boundary.input_token = self.grants.input_token
        if self.boundary.handler is not None:
            self.boundary.handler.key_repeat_enabled = bool(
                self.grants.allowed(self.grants.input_token) and self.boundary._repeat_enabled)
        self.data.config_gate.set()
        await self.reconcile_clients()

    async def drain(self):
        if self.boundary is not None:
            await self.boundary._drain()

    async def revoke(self):
        self.grants.revoke()
        try:
            if self.boundary is not None:
                self.boundary._blocked = True
                await self.update_sessions()
                await self.drain()
        finally:
            await asyncio.gather(*(p.close(code=1008) for p in list(self.pipes)))

    async def watch(self):
        pressure_checked = 0
        try:
            while True:
                await asyncio.sleep(.1)
                expired = (not self.grants.live() if self.grants.initialized
                    else time.monotonic() - self.started_at >= 60)
                if not self.running() or expired or self.files is not None and self.files.faulted:
                    reason = "grant_expired" if expired else "file_observer"
                    if not self.running():
                        reason = "process_gone"
                    logging.getLogger(__name__).warning("Browser execution revoked: reason=%s", reason)
                    self.faulted = True
                    try:
                        await self.revoke()
                    finally:
                        if self.files is not None and self.files.faulted:
                            await self.retire_file_observer()
                    return
                if time.monotonic() - pressure_checked >= 2 and resources.pressure():
                    pressure_checked = time.monotonic()
                    with contextlib.suppress(Exception):
                        await sandbox.notify_memory_pressure(self.endpoint)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.faulted = True
            self.grants.revoke()
            for pipe in list(self.pipes):
                await pipe.close(code=1011)

    def _signal_process(self, process, *, force=False):
        pid = getattr(process, "pid", None)
        if isinstance(pid, int) and pid > 0 and pid in self._process_groups and pid != os.getpgrp():
            sig = signal.SIGKILL if force else signal.SIGTERM
            try:
                os.killpg(pid, sig)
                return
            except ProcessLookupError:
                return
        if force:
            process.kill()
        else:
            process.terminate()

    async def _reap_process_group(self, pgid):
        if pgid not in self._process_groups:
            return
        if pgid <= 0 or pgid == os.getpgrp():
            self._process_groups.discard(pgid)
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                self._process_groups.discard(pgid)
                return
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                self._process_groups.discard(pgid)
                return
            for _ in range(40):
                try:
                    os.killpg(pgid, 0)
                except ProcessLookupError:
                    self._process_groups.discard(pgid)
                    return
                await asyncio.sleep(0.05)
        raise RuntimeError("process_group_not_reaped")

    async def retire_file_observer(self):
        if self.running():
            with contextlib.suppress(ProcessLookupError):
                self._signal_process(self.child, force=False)
            try:
                await asyncio.to_thread(self.child.wait, 8)
            except subprocess.TimeoutExpired:
                return  # Explicit stop retains ownership of an unconfirmed child.
        async with self.files.operation_lock:
            await self.files.recover_downloads()

    async def stop(self, *, terminal_state="retired"):
        if self.watcher is not None:
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
            self.watcher = None
        # Process retirement is still attempted after a failed input/stream drain.
        failure = None
        try:
            await self.revoke()
        except Exception:
            pass  # Confirmed process/transport death below supersedes an input ACK.
        finally:
            if self.server is not None:
                try:
                    await self.server.stop_server()
                except Exception as error:
                    failure = error
            for process in (self.child, self.display):
                if process is not None:
                    try:
                        if process.poll() is None:
                            self._signal_process(process, force=False)
                            try:
                                await asyncio.to_thread(process.wait, 8)
                            except subprocess.TimeoutExpired:
                                self._signal_process(process, force=True)
                                await asyncio.to_thread(process.wait, 8)
                        pid = getattr(process, "pid", None)
                        if isinstance(pid, int) and pid in self._process_groups:
                            await self._reap_process_group(pid)
                    except Exception as error:
                        failure = error
            for pgid in list(self._process_groups):
                try:
                    await self._reap_process_group(pgid)
                except Exception as error:
                    failure = error
        if failure is not None or any(p.poll() is None for p in (self.child, self.display) if p is not None):
            self.faulted = True
            raise protocol.Uncertain("browser_retirement_unconfirmed") from None
        if self.files is not None:
            async with self.files.operation_lock:
                await self.files.recover_downloads()
                self.schedule_file_sweep(self.launch_id, self.files.sweep_read_deadlines())
                await self.files.close()
                self.files = None
        if self.launch_id is not None:
            # DW-3: Remove ephemeral per-launch scratch (Xauthority, sockets,
            # launch home) while retaining <state>/profiles/<profile_id>/chrome-profile.
            directory = self.state / self.launch_id
            if directory.exists():
                info = directory.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    raise protocol.Uncertain("browser_retirement_unconfirmed")
                shutil.rmtree(directory)
            if self.profile_dir is not None and self.profile_dir.exists() and not self.profile_dir.is_symlink():
                clean_stale_singleton_artifacts(self.profile_dir, processes_gone=True)
            self.record(self.launch_id, terminal_state)
            self.release_profile_epoch(self.profile_id)
        self.release_profile_lock()
        self.child = self.display = self.server = self.data = self.boundary = None
        self.launch_id = None
        self.profile_dir = None
        self.directory = None
        self.sequence = 0
        return {"state": "retired", "connected": [], "profile_retained": True, "profile_id": self.profile_id}

    def _require_quiesced(self, profile_id, *, error):
        if self.launch_id is not None or self.running() or self.child is not None or self.display is not None:
            raise protocol.Rejected(error)
        if self.database.execute("SELECT 1 FROM launches WHERE state NOT IN ('retired', 'failed')").fetchone():
            raise protocol.Rejected(error)
        if self.database.execute("SELECT 1 FROM profile_leases WHERE profile_id=? AND state!='idle'", (profile_id,)).fetchone():
            raise protocol.Rejected(error)

    def _checkpoint_files(self, profile_id, epoch):
        chrome_profile = self.chrome_profile_dir(profile_id)
        if has_running_chrome_processes(chrome_profile):
            raise protocol.Rejected("browser_running_checkpoint_refused")
        clean_stale_singleton_artifacts(chrome_profile, processes_gone=True)
        sandbox.purge_login_data(chrome_profile)
        pruned = prune_transient_caches(chrome_profile)
        checkpoints_dir = self.profile_root(profile_id) / "checkpoints"
        checkpoints_dir.mkdir(mode=0o700, exist_ok=True)
        _require_private_dir(checkpoints_dir, error="private_profile_required")
        manifest_path = checkpoints_dir / "manifest.json"
        prior_current = None
        generation = 1
        if manifest_path.exists() or manifest_path.is_symlink():
            _require_private_file(manifest_path, error="private_profile_required")
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (not isinstance(existing, dict) or existing.get("schema") != CHECKPOINT_SCHEMA
                    or existing.get("profile_id") != profile_id):
                raise RuntimeError("invalid_checkpoint_manifest")
            prior_current = existing.get("current")
            if isinstance(prior_current, dict) and type(prior_current.get("generation")) is int:
                generation = prior_current["generation"] + 1
        archive_name = f"gen-{generation:06d}.tar.gz"
        archive_path = checkpoints_dir / archive_name
        temporary = checkpoints_dir / f"{archive_name}.tmp.{secrets.token_hex(8)}"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream_file:
                os.fchmod(stream_file.fileno(), 0o600)
                with tarfile.open(fileobj=stream_file, mode="w:gz", dereference=False) as archive:
                    def accept(member):
                        if not (member.isfile() or member.isdir()) or not _safe_archive_member(member.name):
                            return None
                        if PurePosixPath(member.name).name.startswith("Login Data"):
                            return None
                        member.uid = member.gid = 0
                        member.uname = member.gname = ""
                        member.mode = 0o700 if member.isdir() else 0o600
                        return member
                    archive.add(chrome_profile, arcname="chrome-profile", filter=accept)
                stream_file.flush()
                os.fsync(stream_file.fileno())
            os.replace(temporary, archive_path)
            _fsync_dir(checkpoints_dir)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        digest = _sha256_file(archive_path)
        size = archive_path.stat().st_size
        current_entry = {
            "generation": generation,
            "file": archive_name,
            "size": size,
            "sha256": digest,
            "created_at": time.time(),
        }
        manifest = {
            "schema": CHECKPOINT_SCHEMA,
            "profile_id": profile_id,
            "epoch": epoch,
            "current": current_entry,
            "previous": prior_current,
        }
        _write_private_json(manifest_path, manifest)
        retained_files = {archive_name, "manifest.json"}
        if isinstance(prior_current, dict) and isinstance(prior_current.get("file"), str):
            retained_files.add(prior_current["file"])
        for entry in checkpoints_dir.iterdir():
            if entry.name not in retained_files:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink(missing_ok=True)
        retained_generations = [g["generation"] for g in (current_entry, prior_current) if isinstance(g, dict)]
        return {
            "state": "checkpointed",
            "profile_id": profile_id,
            "profile_epoch": epoch,
            "generation": generation,
            "file": archive_name,
            "size": size,
            "sha256": digest,
            "pruned_caches": pruned,
            "retained_generations": retained_generations,
        }

    def checkpoint(self, profile_id=DEFAULT_PROFILE_ID):
        """Create a quiesced, cache-pruned generation archive retaining current + previous."""
        profile_id = protocol.profile_identifier(profile_id)
        self._require_quiesced(profile_id, error="browser_running_checkpoint_refused")
        row = self.database.execute(
            "SELECT epoch FROM profile_leases WHERE profile_id=?", (profile_id,)
        ).fetchone()
        epoch = row[0] if row is not None else 0
        lock_fd = self.acquire_profile_lock(profile_id)
        try:
            return self._checkpoint_files(profile_id, epoch)
        finally:
            self.release_profile_lock(lock_fd)

    async def checkpoint_async(self, profile_id=DEFAULT_PROFILE_ID):
        profile_id = protocol.profile_identifier(profile_id)
        self._require_quiesced(profile_id, error="browser_running_checkpoint_refused")
        row = self.database.execute(
            "SELECT epoch FROM profile_leases WHERE profile_id=?", (profile_id,)
        ).fetchone()
        epoch = row[0] if row is not None else 0
        lock_fd = self.acquire_profile_lock(profile_id)
        try:
            return await asyncio.to_thread(self._checkpoint_files, profile_id, epoch)
        finally:
            self.release_profile_lock(lock_fd)

    def _wipe_profile_files(self, profile_id):
        root = self.profile_root(profile_id)
        chrome_profile = root / "chrome-profile"
        checkpoints_dir = root / "checkpoints"
        if chrome_profile.parent != root or checkpoints_dir.parent != root:
            raise RuntimeError("private_profile_required")
        has_chrome_profile = chrome_profile.exists() or chrome_profile.is_symlink()
        has_checkpoints = checkpoints_dir.exists() or checkpoints_dir.is_symlink()
        if has_chrome_profile:
            _require_private_dir(chrome_profile, error="private_profile_required")
            if has_running_chrome_processes(chrome_profile):
                raise protocol.Rejected("browser_running_reset_refused")
        if has_checkpoints:
            _require_private_dir(checkpoints_dir, error="private_profile_required")
        # Wipe checkpoints BEFORE chrome-profile so an interrupted reset never leaves
        # pre-reset backup generations behind on disk.
        if has_checkpoints:
            shutil.rmtree(checkpoints_dir)
        if has_chrome_profile:
            shutil.rmtree(chrome_profile)
        chrome_profile.mkdir(mode=0o700)
        sandbox.seed_profile_preferences(chrome_profile)
        sandbox.purge_login_data(chrome_profile)
        _fsync_dir(root)

    def _bump_idle_epoch(self, profile_id):
        with self.database:
            row = self.database.execute(
                "SELECT epoch FROM profile_leases WHERE profile_id=?", (profile_id,)
            ).fetchone()
            epoch = (row[0] if row is not None else 0) + 1
            self.database.execute(
                """INSERT INTO profile_leases(profile_id, epoch, launch_id, state) VALUES (?, ?, NULL, 'idle')
                   ON CONFLICT(profile_id) DO UPDATE SET epoch=excluded.epoch, launch_id=NULL, state='idle'""",
                (profile_id, epoch),
            )
        return epoch

    def reset_profile(self, profile_id=DEFAULT_PROFILE_ID):
        """Explicitly wipe retained cookies/site storage/history and checkpoints; Vault is external."""
        profile_id = protocol.profile_identifier(profile_id)
        self._require_quiesced(profile_id, error="browser_running_reset_refused")
        lock_fd = self.acquire_profile_lock(profile_id)
        try:
            self._wipe_profile_files(profile_id)
            epoch = self._bump_idle_epoch(profile_id)
            return {
                "state": "reset",
                "profile_id": profile_id,
                "profile_epoch": epoch,
                "vault_preserved": True,
            }
        finally:
            self.release_profile_lock(lock_fd)

    async def reset_profile_async(self, profile_id=DEFAULT_PROFILE_ID):
        profile_id = protocol.profile_identifier(profile_id)
        self._require_quiesced(profile_id, error="browser_running_reset_refused")
        lock_fd = self.acquire_profile_lock(profile_id)
        try:
            await asyncio.to_thread(self._wipe_profile_files, profile_id)
            epoch = self._bump_idle_epoch(profile_id)
            return {
                "state": "reset",
                "profile_id": profile_id,
                "profile_epoch": epoch,
                "vault_preserved": True,
            }
        finally:
            self.release_profile_lock(lock_fd)

    def schedule_file_sweep(self, identity, deadline):
        previous = self.file_sweeps.pop(identity, None)
        if previous is not None:
            previous.cancel()
        if deadline is not None:
            self.file_sweeps[identity] = asyncio.get_running_loop().call_later(
                max(0.01, deadline - time.time()), self.sweep_retired_files, identity)

    def sweep_retired_files(self, identity):
        self.file_sweeps.pop(identity, None)
        try:
            files = file_bridge.Files(self.state / "outbox" / identity, identity)
            try:
                self.schedule_file_sweep(identity, files.sweep_read_deadlines())
            finally:
                files.db.close()
        except (OSError, ValueError, sqlite3.Error) as error:
            logging.getLogger(__name__).warning("Browser outbox sweep failed: kind=%s", type(error).__name__)

    def restore_file_sweeps(self):
        outbox = self.state / "outbox"
        for row in self.database.execute("SELECT id FROM launches WHERE state='retired'"):
            identity = file_bridge.identifier(row[0])
            if (outbox / identity / "files.sqlite3").is_file():
                self.sweep_retired_files(identity)

    async def execute(self, value):
        operation, body, identity = value["op"], value["body"], value["launch_id"]
        if operation == "files":
            if not self.database.execute("SELECT 1 FROM launches WHERE id=?", (identity,)).fetchone():
                raise protocol.Rejected("stale_browser_request")
            if identity == self.launch_id and self.files is not None:
                if body["action"] not in {"list", "read", "ack", "discard"} and (not self.grants.live() or self.faulted):
                    raise protocol.Rejected("browser_unavailable")
                return await self.files.execute(body)
            if body["action"] not in {"list", "read", "ack", "discard"}:
                raise protocol.Rejected("stale_browser_request")
            retired = file_bridge.Files(self.state / "outbox" / identity, identity)
            try:
                await retired.recover_downloads()
                return await retired.execute(body)
            finally:
                self.schedule_file_sweep(identity, retired.sweep_read_deadlines())
                await retired.close()
        async with self.command_lock:
            if operation == "start":
                if self.launch_id is not None:
                    raise protocol.Rejected("browser_already_owned")
                self.sequence = value["sequence"]
                if "profile_id" in body:
                    return await self.start(identity, profile_id=body["profile_id"])
                return await self.start(identity)
            if operation == "checkpoint":
                return await self.checkpoint_async(body.get("profile_id", DEFAULT_PROFILE_ID))
            if operation == "reset_profile":
                return await self.reset_profile_async(body.get("profile_id", DEFAULT_PROFILE_ID))
            # A lost stop reply is reconciled from the durable retirement receipt.
            # This never repeats launch or replaces a newer generation.
            if identity != self.launch_id and operation in {"status", "stop"}:
                row = self.database.execute("SELECT state FROM launches WHERE id=?", (identity,)).fetchone()
                if row in {("retired",), ("failed",)}:
                    return {"state": "retired", "connected": [], "faulted": False}
            if identity != self.launch_id or value["sequence"] <= self.sequence:
                raise protocol.Rejected("stale_browser_request")
            self.sequence = value["sequence"]
            if operation == "status":
                return self.status()
            if operation == "stop":
                return await self.stop()
            if not self.running() or self.faulted:
                raise protocol.Rejected("browser_unavailable")
            if operation in {"publish", "renew"}:
                ttl = min(body["ttl"], body["not_after"] - time.time())
                protocol.duration(ttl)
                if operation == "publish":
                    holder = protocol.grants(body["table"])
                    # Revoke old input before waiting for its in-flight X11 ACK.
                    if holder != self.grants.input_token:
                        self.boundary._blocked = True
                        await self.drain()
                    self.grants.publish(body["table"], ttl)
                    if self.files is not None:
                        self.files.visibility(**body.get("files", {"private": True, "producer": "user"}))
                    self.boundary._blocked = False
                    await self.update_sessions()
                else:
                    self.grants.renew(ttl)
                return self.status()
            if operation == "freeze":
                self.grants.freeze(value["request_id"])
                await self.drain()
                return {"freeze_id": value["request_id"], "drained": True}
            if operation == "thaw":
                self.grants.thaw(body["freeze_id"])
                await self.update_sessions()
                return {"released": True}
            if operation == "drain":
                await self.drain()
                return {"drained": True}
            raise protocol.Rejected("invalid_operation")

    def application(self):
        from aiohttp import web, ClientSession, ClientTimeout, UnixConnector, WSMsgType

        @web.middleware
        async def authenticated(request, handler):
            supplied = request.headers.get("X-Radhouse-Browser-Service", "")
            if not hmac.compare_digest(supplied.encode(), self.credential.encode()):
                return web.json_response({"error": "unauthorized"}, status=401)
            try:
                return await handler(request)
            except protocol.Rejected:
                return web.json_response({"error": "browser_request_rejected"}, status=409)
            except web.HTTPException:
                raise
            except Exception as error:
                # Never log exception text, URLs, request bodies or credentials.
                frame = error.__traceback__
                while frame is not None and frame.tb_next is not None:
                    frame = frame.tb_next
                location = (Path(frame.tb_frame.f_code.co_filename).name, frame.tb_lineno) if frame else ('unknown', 0)
                logging.getLogger(__name__).warning('Browser request failed: kind=%s source=%s:%s',
                    type(error).__name__, *location)
                return web.json_response({"error": "browser_outcome_unconfirmed"}, status=503)

        async def rpc(request):
            try:
                value = protocol.request(await request.json())
            except (ValueError, TypeError, KeyError):
                return web.json_response({"error": "invalid_request"}, status=400)
            result = await self.execute(value)
            return web.json_response({**{k: value[k] for k in ("schema", "launch_id", "request_id", "sequence")},
                "data": result}, headers={"Cache-Control": "no-store"})

        def current(request):
            if (not self.running() or self.faulted or self.grants.initialized and not self.grants.live()
                    or request.headers.get("X-Radhouse-Browser-Launch") != self.launch_id):
                raise protocol.Rejected("stale_browser_transport")

        async def cdp(request):
            current(request)
            if len(self.pipes) >= 32:
                raise protocol.Rejected("browser_transport_capacity")
            remote, upstream = await asyncio.open_connection("127.0.0.1", urlsplit(self.endpoint).port)
            ws = web.WebSocketResponse(max_msg_size=protocol.MAX_FRAME)
            await ws.prepare(request)
            self.pipes.add(ws)

            async def upload():
                async for message in ws:
                    if message.type != WSMsgType.BINARY:
                        break
                    upstream.write(message.data)
                    await upstream.drain()

            async def download():
                while data := await remote.read(65536):
                    await ws.send_bytes(data)

            tasks = [asyncio.create_task(upload()), asyncio.create_task(download())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                upstream.close()
                await upstream.wait_closed()
                await ws.close()
                self.pipes.discard(ws)
            return ws

        async def viewer(request):
            current(request)
            tail = request.match_info["tail"]
            if (not self.grants.live() or ".." in tail or tail.startswith("/")
                    or "/api/" in "/" + tail and tail not in {"api/status", "api/health", "api/websockets"}):
                raise protocol.Rejected("stream_request_rejected")
            url = "http://localhost/chat/browser/stream/" + tail
            async with ClientSession(connector=UnixConnector(path=str(self.directory / STREAM_SOCKET)),
                    timeout=ClientTimeout(total=None, connect=5), trust_env=False) as client:
                if request.headers.get("Upgrade", "").lower() == "websocket":
                    if tail != "api/websockets":
                        raise protocol.Rejected("stream_request_rejected")
                    protocols = tuple(p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(","))
                    async with client.ws_connect(url, protocols=protocols, max_msg_size=protocol.MAX_FRAME) as upstream:
                        ws = web.WebSocketResponse(protocols=("selkies",), max_msg_size=128 * 1024)
                        await ws.prepare(request)
                        self.pipes.add(ws)

                        async def copy(source, destination):
                            async for message in source:
                                if message.type == WSMsgType.TEXT:
                                    await destination.send_str(message.data)
                                elif message.type == WSMsgType.BINARY:
                                    await destination.send_bytes(message.data)
                                else:
                                    break
                        tasks = [asyncio.create_task(copy(ws, upstream)), asyncio.create_task(copy(upstream, ws))]
                        try:
                            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            for task in tasks:
                                task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                            await ws.close()
                            self.pipes.discard(ws)
                        return ws
                capability = request.headers.get("X-Radhouse-Stream-Token", "")
                async with client.get(url, headers={"Authorization": "Bearer " + capability},
                        allow_redirects=False, timeout=ClientTimeout(total=15)) as response:
                    chunks, size = [], 0
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > 16 * 1024 * 1024:
                            raise protocol.Rejected("stream_asset_too_large")
                        chunks.append(chunk)
                    return web.Response(body=b"".join(chunks), status=response.status,
                        headers={"Content-Type": response.headers.get("Content-Type", "application/octet-stream"),
                                 "Cache-Control": "no-store"})

        app = web.Application(middlewares=[authenticated], client_max_size=protocol.MAX_BODY)
        app.router.add_post("/v1/request", rpc)
        app.router.add_get("/v1/cdp", cdp)
        app.router.add_get("/chat/browser/stream/{tail:.*}", viewer)
        return app


async def run(args):
    from aiohttp import web
    os.umask(0o077)
    credential = (
        Path(args.credential_file).read_text().strip()
        if args.credential_file
        else os.environ.get("RADHOUSE_BROWSER_CREDENTIAL", "").strip()
    )
    guest = Guest(args.state, args.proxy, credential)
    if getattr(args, "reconcile_on_boot", False):
        guest.reconcile_on_boot()
    guest.restore_file_sweeps()
    runner = web.AppRunner(guest.application(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, args.bind, args.port).start()
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)
    try:
        await stopped.wait()
    finally:
        try:
            await guest.stop()
        finally:
            await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=os.environ.get("RADHOUSE_BROWSER_STATE"))
    parser.add_argument("--proxy", default=os.environ.get("RADHOUSE_PUBLIC_PROXY"))
    parser.add_argument("--credential-file", default=os.environ.get("RADHOUSE_BROWSER_CREDENTIAL_FILE"))
    parser.add_argument("--bind", default=os.environ.get("RADHOUSE_BROWSER_BIND", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("RADHOUSE_BROWSER_PORT", "8080")))
    parser.add_argument(
        "--reconcile-on-boot",
        action="store_true",
        default=os.environ.get("RADHOUSE_BROWSER_RECONCILE_ON_BOOT") == "1",
        help="Reconcile stale active launches and profile leases left by an unclean container stop before serving.",
    )
    args = parser.parse_args()
    if not args.state or not args.proxy or (not args.credential_file and not os.environ.get("RADHOUSE_BROWSER_CREDENTIAL")):
        parser.error("--state, --proxy, and --credential-file (or corresponding RADHOUSE_* env vars) are required")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
