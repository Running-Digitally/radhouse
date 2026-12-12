"""One-time Compose owner enrollment. Existing stores are never rotated here."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
import fcntl
import os
from pathlib import Path
import secrets
import stat
import tempfile
import time
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
import pyotp
from pydantic import BaseModel, ConfigDict, Field, SecretStr
import qrcode

from radhouse.auth.local import LocalAuthService, provision_local_user
from .__main__ import _write_private_json
from .app import STATIC


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{2,63}$")
    setup_code: SecretStr = SecretStr("")


class Finish(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    password: SecretStr = Field(min_length=14, max_length=1024)
    code: str = Field(pattern=r"^[0-9]{6}$")


def _private_directory(root):
    info = root.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _unused(config):
    return (_private_directory(config.parent) and not os.path.lexists(config)
            and not any(config.parent.glob("auth.sqlite3*"))
            and not any(config.parent.glob("chat.sqlite3*")))


@contextmanager
def _enrollment_lock(root):
    if not _private_directory(root):
        raise ValueError("invalid_setup_directory")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _pending_config(config):
    return config.with_name(f".{config.name}.enrolling")


def _recover(config, fd):
    """Finish publishing an owner already written to disk after an interruption."""
    journal = _pending_config(config)
    if os.path.lexists(config) or not os.path.lexists(journal):
        return
    info = journal.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("invalid_enrollment_journal")
    if os.path.lexists(config.with_name("auth.sqlite3")):
        os.replace(journal, config)
    else:
        journal.unlink()
    os.fsync(fd)


def recover_interrupted_setup(config):
    if os.path.lexists(_pending_config(config)):
        with _enrollment_lock(config.parent) as fd:
            _recover(config, fd)


def _token(name):
    value = Path(os.environ[name]).read_text().strip()
    if len(value) < 24:
        raise ValueError("invalid_internal_service_token")
    return value


def _create(config, origin, username, password, secret, code):
    """Serialize across processes. Never let provisioning rotate an existing account."""
    root = config.parent
    with _enrollment_lock(root) as fd:
        _recover(config, fd)
        if not _unused(config):
            raise ValueError("already_enrolled")
        key = Fernet.generate_key().decode()
        secure = origin.startswith("https://")
        data = dict(origin=origin, owner_id=username, auth_db_path=str(root / "auth.sqlite3"),
                    auth_encryption_key=key, transcript_path=str(root / "chat.sqlite3"),
                    hermes_endpoint="http://hermes-v1:8642", sidecar_endpoint="http://radhouse-sidecar:8643",
                    hermes_bearer=_token("RADHOUSE_HERMES_TOKEN_FILE"),
                    sidecar_bearer=_token("RADHOUSE_SIDECAR_TOKEN_FILE"),
                    secure_cookie=secure, document_access_enabled=True, browser_enabled=True,
                    browser_streaming_enabled=True)
        auth = LocalAuthService(data["auth_db_path"], encryption_key=key,
                                expected_origin=origin, secure_cookie=secure)
        # Complete and close the SQLite database before making it visible at
        # its normal path. A journal makes the configuration recoverable from
        # that point onward. Before it, a new enrollment can safely retry.
        with tempfile.TemporaryDirectory(prefix=".owner-setup-", dir=root) as staged:
            database = Path(staged) / "auth.sqlite3"
            provision_local_user(database, encryption_key=key, principal_id=username,
                                 username=username, password=password, totp_secret=secret)
            if database.with_name("auth.sqlite3-wal").exists():
                raise ValueError("setup_auth_database_needs_checkpoint")
            with database.open("rb") as stream:
                os.fsync(stream.fileno())
            _write_private_json(_pending_config(config), data)
            os.fsync(fd)
            os.link(database, data["auth_db_path"])
            os.fsync(fd)
            _recover(config, fd)
        return auth, auth.login(username, password, code, "first-run", remember_browser=False)


def _error(name, status=403):
    return JSONResponse({"error": name}, status_code=status)


class FirstRun:
    """Serve the short setup UI, then hand all traffic to the normal app and lifespan."""
    def __init__(self, config, factory):
        if not _unused(config):
            raise ValueError("existing_workspace_requires_config")
        self.active = None
        origin = os.environ["RADHOUSE_ORIGIN"].rstrip("/")
        target = urlsplit(origin)
        local = (target.hostname in ("127.0.0.1", "localhost", "::1")
                 and os.getenv("RADHOUSE_WEB_BIND") in ("127.0.0.1", "::1"))
        setup_code = os.getenv("RADHOUSE_SETUP_CODE", "")
        if (not local and (target.scheme != "https" or len(setup_code) < 24)
                or (setup_code and (not setup_code.isascii() or len(setup_code) < 24))
                or target.scheme not in ("http", "https") or not target.hostname or target.username
                or target.password or target.path or target.query or target.fragment):
            raise ValueError("first_run_requires_local_binding_or_https_and_private_setup_code")
        pending = {}
        lock = asyncio.Lock()
        stack = AsyncExitStack()

        @asynccontextmanager
        async def lifespan(app):
            async with stack:
                yield
        app = self.wizard = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

        @app.middleware("http")
        async def protect(request, call_next):
            h = request.headers
            if request.url.path == "/healthz" and request.method == "GET":
                return JSONResponse({"status": "setup"})
            if (h.get("host") != target.netloc or
                    (local and any(k in h for k in ("forwarded", "x-forwarded-for", "x-forwarded-host"))) or
                    (request.method != "GET" and
                     (h.get("origin") != origin or h.get("x-radhouse-setup") != "1" or
                      h.get("content-type") != "application/json" or
                      not h.get("content-length", "").isdigit() or int(h["content-length"]) > 8192))):
                return _error("invalid_setup_origin")
            response = await call_next(request)
            response.headers.update({"Cache-Control":"no-store", "X-Content-Type-Options":"nosniff",
                "Referrer-Policy":"no-referrer", "X-Frame-Options":"DENY",
                "Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
            return response

        @app.exception_handler(RequestValidationError)
        async def invalid(*_):
            return _error("invalid_setup", 422)

        @app.get("/")
        @app.get("/setup")
        def page():
            return FileResponse(STATIC / "setup.html")

        @app.get("/setup/{asset}")
        def assets(asset: str):
            if asset == "options":
                return {"requires_code": bool(setup_code)}
            if asset not in {"setup.js", "setup.css"}:
                return _error("not_found", 404)
            return FileResponse(STATIC / asset)

        @app.post("/setup/start")
        async def start(body: Start):
            attempt = body.setup_code.get_secret_value()
            if not attempt.isascii() or not secrets.compare_digest(attempt, setup_code):
                return _error("invalid_setup_code")
            now = time.monotonic()
            for token, (_, _, expiry) in list(pending.items()):
                if now > expiry:
                    pending.pop(token)
            if len(pending) >= 20:
                return _error("setup_busy", 429)
            secret = pyotp.random_base32()
            qr = qrcode.QRCode(border=4)
            qr.add_data(pyotp.TOTP(secret).provisioning_uri(name=body.username, issuer_name="Radhouse"))
            ticket = secrets.token_urlsafe(32)
            pending[ticket] = (body.username, secret, now + 600)
            response = JSONResponse({"secret": secret, "qr": qr.get_matrix()})
            response.set_cookie("rh_enroll", ticket, secure=target.scheme == "https", httponly=True,
                                max_age=600, samesite="strict", path="/setup")
            return response

        @app.post("/setup/finish")
        async def finish(body: Finish, request: Request):
            async with lock:
                entry = pending.get(request.cookies.get("rh_enroll"))
                if not entry or self.active or time.monotonic() > entry[2]:
                    return _error("setup_expired", 409)
                username, secret, _ = entry
                if not pyotp.TOTP(secret).verify(body.code):
                    return _error("invalid_code", 422)
                try:
                    auth, session = await asyncio.to_thread(_create, config, origin, username,
                                                           body.password.get_secret_value(), secret, body.code)
                except Exception:
                    if not config.is_file():
                        return _error("setup_failed", 503)
                    # The time step may have changed between verification and login.
                    auth = session = None
                workspace = await asyncio.to_thread(factory)
                await stack.enter_async_context(workspace.router.lifespan_context(workspace))
                self.active = workspace
                pending.clear()
                response = JSONResponse({"next": "/settings?welcome=1" if session else "/"})
                response.delete_cookie("rh_enroll", path="/setup")
                if session:
                    response.set_cookie(auth.cookie_name, session.token, max_age=43200,
                                        secure=auth.secure_cookie, httponly=True, samesite="strict", path="/")
                return response

    async def __call__(self, scope, receive, send):
        await (self.active or self.wizard)(scope, receive, send)
