"""Library authority and bounded browser transfers; no raw host paths in APIs."""
import base64
import hashlib
import inspect
import os
import re
import time
from contextlib import suppress
from threading import Lock
from uuid import NAMESPACE_URL, uuid4, uuid5

from .types import Rejected
from .attachments import classify, validate_name

CHUNK = 32768
SUPPORTED_BROWSER_NETWORK_KINDS = frozenset({"space-browser-v1", "container-browser-v1"})


def supports_browser_files_network(network):
    """True for remote browser containment modes that serve the DW-2 files contract."""
    return isinstance(network, dict) and network.get("kind") in SUPPORTED_BROWSER_NETWORK_KINDS


def download_idle_seconds():
    seconds = int(os.environ.get("RADHOUSE_BROWSER_DOWNLOAD_IDLE_SECONDS", 20))
    if seconds < 2:
        raise ValueError("invalid_browser_download_limits")
    return seconds


class BrowserFiles:
    def __init__(self, browser, *, guest_client=None):
        self.browser = browser
        self.store = browser.store
        self.owner = browser.owner_id
        self.guest_client = guest_client if guest_client is not None else getattr(browser, "guest_client", None)
        self._guest_lock = Lock()
        self.collect_lock = Lock()
        self.pending_count = 0
        self.unavailable = False
        self.previous_unavailable = False
        self.max_download_bytes = int(os.environ.get("RADHOUSE_BROWSER_DOWNLOAD_MAX_BYTES", 128 * 1024**2))
        if self.max_download_bytes < 1:
            raise ValueError("invalid_browser_download_limits")
        self.download_idle = download_idle_seconds()

    def _use_direct_guest(self):
        return self.guest_client is not None and getattr(self.browser, "hermes", None) is None

    def _guest_request(self, operation, *, timeout, launch_id=None, conflict_code="browser_control_changed", **body):
        if launch_id is not None and (type(launch_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", launch_id)):
            raise Rejected(conflict_code, 409)
        with self._guest_lock:
            request_fn = self.guest_client.request
            try:
                params = inspect.signature(request_fn).parameters
                supports_launch_id = "launch_id" in params or any(
                    param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
                )
            except (TypeError, ValueError):
                supports_launch_id = False
            kwargs = {"timeout": timeout, **body}
            if launch_id is not None:
                if supports_launch_id:
                    kwargs["launch_id"] = launch_id
                elif launch_id != getattr(self.guest_client, "launch_id", None):
                    raise Rejected(conflict_code, 409)
            try:
                result = request_fn(operation, **kwargs)
            except Rejected:
                raise
            except Exception as exc:
                if type(exc).__name__ == "Rejected":
                    raise Rejected(conflict_code, 409) from None
                raise Rejected("browser_unavailable", 503) from None
        if type(result) is not dict:
            raise Rejected("browser_unavailable", 503)
        return dict(result)

    def _authorize_direct_human(self, session, tab, binding):
        if hasattr(self.browser, "binding"):
            self.browser.binding(session, tab)
        elif getattr(session, "principal_id", None) != self.owner:
            raise Rejected("owner_access_required", 403)
        if (type(binding) is not dict
                or type(binding.get("generation")) is not str or not 1 <= len(binding["generation"]) <= 200
                or type(binding.get("revision")) is not int or binding["revision"] < 1
                or type(binding.get("lease_id")) is not str or not 1 <= len(binding["lease_id"]) <= 200):
            raise Rejected("browser_control_changed", 409)
        authorize_lease = getattr(self.browser, "authorize_lease", None)
        if callable(authorize_lease):
            authorize_lease(session, tab, binding)
        status = self._guest_request("status", timeout=15)
        if status.get("state") != "running" or status.get("faulted") is not False:
            raise Rejected("browser_control_changed", 409)

    def human(self, session, tab, binding, value):
        if self._use_direct_guest():
            if type(value) is not dict or value.get("action") not in {"list", "begin", "write", "commit", "cancel"}:
                raise Rejected("invalid_request", 422)
            self._authorize_direct_human(session, tab, binding)
            if value["action"] == "commit":
                frozen = self._guest_request("freeze", timeout=15)
                freeze_id = frozen.get("freeze_id")
                if (type(freeze_id) is not str or not re.fullmatch(r"[a-f0-9]{32}", freeze_id)
                        or frozen.get("drained") is not True):
                    raise Rejected("browser_control_changed", 409)
                thaw_failed = False
                try:
                    result = self._guest_request("files", timeout=120, **value)
                finally:
                    try:
                        thawed = self._guest_request("thaw", timeout=15, freeze_id=freeze_id)
                        if thawed.get("released") is not True:
                            thaw_failed = True
                    except Rejected:
                        thaw_failed = True
                if thaw_failed:
                    raise Rejected("browser_unavailable", 503)
                return result
            result = self._guest_request("files", timeout=15, **value)
            if value["action"] == "list":
                result = {k: v for k, v in result.items() if k != "downloads"}
            return result
        return self.browser._call(session, tab, "files", {**binding, "file": value})

    def chooser(self, session, tab, binding):
        return self.human(session, tab, binding, {"action": "list"})

    def upload(self, session, tab, binding, file_id, chooser, destination, recheck):
        original = self.store.upload(self.owner, file_id)
        identity = uuid4().hex
        recheck()
        self.human(session, tab, binding, {"action": "begin", "id": identity,
            "chooser": chooser, "destination": destination, "name": original.name,
            "size": original.size, "sha256": original.sha256})
        with original.open() as stream:
            offset = 0
            while chunk := stream.read(CHUNK):
                recheck()
                result = self.human(session, tab, binding, {"action": "write", "id": identity,
                    "offset": offset, "data": base64.b64encode(chunk).decode()})
                offset += len(chunk)
                if result.get("offset") != offset:
                    raise Rejected("browser_upload_unconfirmed", 409)
        recheck()
        result = self.human(session, tab, binding, {"action": "commit", "id": identity})
        if result.get("applied") is not True:
            raise Rejected("browser_upload_unconfirmed", 409)
        return {"applied": True, "file_id": file_id}

    def remote(self, session_id, launch_id, value):
        if self._use_direct_guest():
            if launch_id is None:
                if value != {"action": "list"}:
                    raise Rejected("browser_download_unconfirmed", 503)
                with self._guest_lock:
                    current_launch = getattr(self.guest_client, "launch_id", None)
                if type(current_launch) is not str or not re.fullmatch(r"[a-f0-9]{32}", current_launch):
                    raise Rejected("browser_download_unconfirmed", 503)
                return {"launches": [{"launch_id": current_launch, "generation": current_launch}]}
            result = self._guest_request(
                "files",
                timeout=self.download_idle,
                launch_id=launch_id,
                conflict_code="browser_download_unconfirmed",
                **value,
            )
            result.pop("chooser", None)
            if value.get("action") == "list" and isinstance(result.get("downloads"), list):
                # Direct guest records have no sidecar provenance DB; fail closed so the
                # guest can never downgrade private or forge producer="assistant".
                result["downloads"] = [
                    {**item, "private": 1, "producer": "user", "run_id": None}
                    if isinstance(item, dict) else item
                    for item in result["downloads"]
                ]
            return result
        return self.browser.hermes.browser_session(session_id, "files",
            {"collector": self.owner, "launch_id": launch_id, "file": value})

    def collect(self):
        session = self.store.browser_session(self.owner)
        if session is None or not getattr(self.browser, "files_enabled", True) or not self.collect_lock.acquire(blocking=False):
            return
        try:
            launches = self.remote(session, None, {"action": "list"})
            self.pending_count = 0
            self.previous_unavailable = False
            for launch in launches["launches"]:
                identity = launch["launch_id"]
                if type(identity) is not str or not re.fullmatch(r"[a-f0-9]{32}", identity):
                    raise Rejected("browser_download_unconfirmed", 503)
                listing = self.remote(session, identity, {"action": "list"})
                self.previous_unavailable |= listing.get('previous_unavailable') is True
                self.pending_count += len(listing["downloads"])
                for download in listing["downloads"]:
                    if download["state"] == "completed":
                        self.receive(session, identity, download)
                        self.pending_count -= 1
            self.unavailable = False
        except Exception:
            self.unavailable = True
            raise
        finally:
            self.collect_lock.release()

    def receive(self, session, launch, download):
        identity = download.get("id")
        size, sha = download.get("size"), download.get("sha256")
        if (type(identity) is not str or not re.fullmatch(r"[a-f0-9]{32}", identity)
                or type(size) is not int or not 0 <= size < 2**53
                or type(sha) is not str or not re.fullmatch(r"[a-f0-9]{64}", sha)
                or type(download.get("private")) not in {int, bool} or download["private"] not in (0, 1)
                or download.get("producer") not in {"user", "assistant"}):
            raise Rejected("browser_download_unconfirmed", 503)
        if size > self.max_download_bytes:
            self.discard(session, launch, identity)
            raise Rejected("browser_download_too_large", 413)
        name = download["name"]
        validate_name(name)
        file_id = str(uuid5(NAMESPACE_URL, "radhouse-browser:" + self.owner + ":" + launch + ":" + identity))
        stream, path = self.store.begin_upload(self.owner, file_id, name)
        committed = False
        try:
            digest, offset, prefix = hashlib.sha256(), 0, bytearray()
            with stream:
                while offset < size:
                    value = self.read_chunk(session, launch, identity, offset)
                    encoded = value.get("data")
                    if (value.get("offset") != offset or value.get("size") != size or value.get("sha256") != sha
                            or type(encoded) is not str or len(encoded) > 4 * ((CHUNK + 2) // 3)):
                        raise Rejected("browser_download_unconfirmed", 503)
                    chunk = base64.b64decode(encoded, validate=True)
                    if not 0 < len(chunk) <= min(CHUNK, size - offset, self.max_download_bytes - offset):
                        raise Rejected("browser_download_unconfirmed", 503)
                    stream.write(chunk)
                    digest.update(chunk)
                    prefix.extend(chunk[:max(0, 4096 - len(prefix))])
                    offset += len(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            if digest.hexdigest() != sha:
                raise Rejected("browser_download_digest_mismatch", 503)
            latest = self.remote(session, launch, {"action": "list"})
            confirmed = next((item for item in latest["downloads"] if item["id"] == identity), None)
            if confirmed is None or any(confirmed.get(key) != download[key] for key in ("sha256", "size", "name")):
                raise Rejected("browser_download_unconfirmed", 503)
            if self._use_direct_guest():
                private = True
                producer = "user"
                run_id = None
            else:
                private = bool(download["private"]) or bool(confirmed.get("private", True))
                producer = download["producer"]
                run_id = download.get("run_id") if download.get("run_id") == confirmed.get("run_id") else None
            media, kind = classify(name, bytes(prefix))
            self.store.commit_upload(self.owner, file_id, name, path, media, kind, sha, size,
                browser={"private": private, "producer": producer, "run_id": run_id,
                    "origin": "browser", "created_at": self.browser.clock()})
            committed = True
            if self.remote(session, launch, {"action": "ack", "id": identity, "sha256": sha}).get("saved") is not True:
                raise Rejected("browser_download_ack_unconfirmed", 503)
        except Exception:
            path.unlink(missing_ok=True)
            if not committed:
                self.discard(session, launch, identity)
            raise
        finally:
            path.unlink(missing_ok=True)

    def read_chunk(self, session, launch, identity, offset):
        start = time.monotonic()
        value = self.remote(session, launch, {"action": "read", "id": identity, "offset": offset})
        if time.monotonic() - start >= self.download_idle:
            raise Rejected("browser_download_stalled", 503)
        return value

    def discard(self, session, launch, identity):
        with suppress(Exception):
            self.remote(session, launch, {"action": "discard", "id": identity})
