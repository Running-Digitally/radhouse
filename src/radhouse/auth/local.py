"""Private 0600 SQLite local accounts with password, TOTP and revocable sessions."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
from typing import Callable
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
import pyotp
from starlette.requests import Request

from radhouse.chat.types import AuthContext, Rejected


_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SCHEMA_VERSION = 1

_SCHEMA_SQL = """
BEGIN IMMEDIATE;
CREATE TABLE accounts (
    principal_id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'operator', 'viewer')),
    active INTEGER NOT NULL DEFAULT 1,
    password_hash TEXT NOT NULL,
    totp_secret_ciphertext BLOB,
    totp_required INTEGER NOT NULL DEFAULT 1,
    last_totp_counter INTEGER,
    conversation_id TEXT UNIQUE NOT NULL,
    project_id TEXT NOT NULL,
    binding_revision INTEGER NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL
);
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    principal_id TEXT NOT NULL REFERENCES accounts(principal_id),
    csrf_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    idle_expires_at REAL NOT NULL,
    absolute_expires_at REAL NOT NULL,
    assurance_until REAL NOT NULL,
    remembered INTEGER NOT NULL DEFAULT 0,
    revoked_at REAL
);
CREATE INDEX sessions_principal ON sessions(principal_id);
CREATE TABLE login_throttles (
    username_hash TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    window_started_at REAL NOT NULL,
    failures INTEGER NOT NULL,
    locked_until REAL,
    PRIMARY KEY (username_hash, source_hash)
);
PRAGMA user_version = 1;
COMMIT;
"""


class LocalAuthError(ValueError):
    """A bounded local-authentication configuration or operation failure."""


def _validate_origin(value: str, *, allow_loopback_http: bool, error: str) -> str:
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        raise LocalAuthError(error)
    try:
        parsed = urlsplit(value)
        scheme_ok = parsed.scheme == "https" or (
            allow_loopback_http and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
        )
        valid = (
            scheme_ok
            and bool(parsed.hostname)
            and re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", parsed.netloc) is not None
            and not parsed.netloc.endswith(":")
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or 1 <= parsed.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid or "?" in value or "#" in value:
        raise LocalAuthError(error)
    return value.rstrip("/")


def _additional_origin(value: str) -> str:
    return _validate_origin(value, allow_loopback_http=False, error="invalid_additional_origin")


def _expected_origin_value(value: str) -> str:
    return _validate_origin(value, allow_loopback_http=True, error="invalid_expected_origin")


@dataclass(frozen=True)
class LocalSession:
    token: str
    csrf_token: str
    principal_id: str
    username: str
    assurance_until: datetime
    conversation_id: str
    binding_revision: int
    project_id: str
    # Effective validated idle/absolute expiry, never an authentication secret.
    expires_at: datetime | None = None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _username(value: str) -> str:
    if not isinstance(value, str):
        raise LocalAuthError("invalid_username")
    normalized = value.strip().lower()
    if not _USERNAME.fullmatch(normalized):
        raise LocalAuthError("invalid_username")
    return normalized


def _fernet(key: str) -> Fernet:
    try:
        return Fernet(key.encode("ascii"))
    except (AttributeError, UnicodeEncodeError, ValueError):
        raise LocalAuthError("invalid_local_auth_key") from None


def _utc_ts(value: datetime) -> float:
    return value.astimezone(timezone.utc).timestamp()


def _from_ts(value: float) -> datetime:
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


def _check_private_file(path: Path) -> None:
    try:
        info = path.lstat()
    except OSError:
        raise LocalAuthError("auth_store_missing") from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise LocalAuthError("auth_store_requires_private_regular_file")


def _ensure_private_file(path: Path) -> None:
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        _check_private_file(path)
    except OSError:
        raise LocalAuthError("auth_store_unavailable") from None
    else:
        os.close(fd)


def _verify_schema(connection: sqlite3.Connection) -> None:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or row[0] != SCHEMA_VERSION:
        raise LocalAuthError("auth_schema_mismatch")


@contextmanager
def _open_db(path: Path, *, write: bool = False):
    _check_private_file(path)
    connection = sqlite3.connect(str(path), timeout=5, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        _verify_schema(connection)
        if write:
            connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
            if write and connection.in_transaction:
                connection.execute("COMMIT")
        except BaseException:
            if write and connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()


def initialize_auth_db(db_path: str | Path) -> Path:
    """Create a mode-0600 SQLite auth database and initialize schema version 1."""
    path = Path(db_path).absolute()
    _ensure_private_file(path)
    connection = sqlite3.connect(str(path), timeout=5, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            if connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                raise LocalAuthError("auth_schema_mismatch")
            connection.executescript(_SCHEMA_SQL)
        elif version != SCHEMA_VERSION:
            raise LocalAuthError("auth_schema_mismatch")
    except LocalAuthError:
        raise
    except sqlite3.Error:
        raise LocalAuthError("auth_store_unavailable") from None
    finally:
        connection.close()
    return path


def provision_local_user(
    db_path: str | Path,
    *,
    encryption_key: str,
    principal_id: str,
    username: str,
    role: str = "admin",
    password: str,
    totp_secret: str | None = None,
    totp_required: bool = True,
    project_id: str = "personal",
    conversation_id: str | None = None,
    now: datetime | None = None,
) -> None:
    """Create or rotate one scoped local account in a 0600 SQLite auth store."""
    normalized = _username(username)
    if role not in {"admin", "operator", "viewer"}:
        raise LocalAuthError("invalid_role")
    if not isinstance(password, str) or not 14 <= len(password) <= 1024:
        raise LocalAuthError("invalid_password")
    if not isinstance(totp_required, bool):
        raise LocalAuthError("invalid_totp_configuration")
    if totp_required or totp_secret is not None:
        if not isinstance(totp_secret, str) or not re.fullmatch(r"[A-Z2-7]{16,128}", totp_secret):
            raise LocalAuthError("invalid_totp_secret")
    if not all(isinstance(item, str) and _IDENTIFIER.fullmatch(item) for item in (principal_id, project_id)):
        raise LocalAuthError("invalid_identifier")
    resolved_conversation = conversation_id or f"{project_id}:{principal_id}:radhouse"
    if not isinstance(resolved_conversation, str) or not _IDENTIFIER.fullmatch(resolved_conversation):
        raise LocalAuthError("invalid_identifier")

    current = _utc_ts(now or datetime.now(timezone.utc))
    password_hash = PasswordHasher().hash(password)
    encrypted_totp = _fernet(encryption_key).encrypt(totp_secret.encode("ascii")) if totp_secret is not None else None
    path = initialize_auth_db(db_path)
    try:
        with _open_db(path, write=True) as connection:
            existing_username = connection.execute(
                "SELECT principal_id FROM accounts WHERE username = ?",
                (normalized,),
            ).fetchone()
            if existing_username is not None and existing_username["principal_id"] != principal_id:
                raise LocalAuthError("binding_conflict")
            existing_conversation = connection.execute(
                "SELECT principal_id FROM accounts WHERE conversation_id = ?",
                (resolved_conversation,),
            ).fetchone()
            if existing_conversation is not None and existing_conversation["principal_id"] != principal_id:
                raise LocalAuthError("binding_conflict")
            connection.execute(
                "INSERT INTO accounts("
                "principal_id,username,role,active,password_hash,totp_secret_ciphertext,"
                "totp_required,last_totp_counter,conversation_id,project_id,binding_revision,updated_at"
                ") VALUES (?,?,?,1,?,?,?,NULL,?,?,1,?) "
                "ON CONFLICT (principal_id) DO UPDATE SET "
                "username=excluded.username,role=excluded.role,active=1,"
                "password_hash=excluded.password_hash,"
                "totp_secret_ciphertext=excluded.totp_secret_ciphertext,"
                "totp_required=excluded.totp_required,"
                "last_totp_counter=NULL,"
                "conversation_id=excluded.conversation_id,"
                "project_id=excluded.project_id,"
                "updated_at=excluded.updated_at",
                (
                    principal_id,
                    normalized,
                    role,
                    password_hash,
                    encrypted_totp,
                    1 if totp_required else 0,
                    resolved_conversation,
                    project_id,
                    current,
                ),
            )
            connection.execute(
                "UPDATE sessions SET revoked_at = ? WHERE principal_id = ? AND revoked_at IS NULL",
                (current, principal_id),
            )
    except LocalAuthError:
        raise
    except sqlite3.Error:
        raise LocalAuthError("local_user_provision_failed") from None


class LocalAuthService:
    def __init__(
        self,
        db_path: str | Path,
        *,
        encryption_key: str,
        expected_origin: str,
        additional_origins: tuple[str, ...] | list[str] = (),
        cookie_name: str = "radhouse_session",
        secure_cookie: bool = True,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        idle_ttl: timedelta = timedelta(minutes=30),
        absolute_ttl: timedelta = timedelta(hours=12),
        remembered_ttl: timedelta = timedelta(days=30),
        assurance_ttl: timedelta = timedelta(minutes=10),
    ):
        if not isinstance(db_path, (str, Path)) or not str(db_path).strip():
            raise LocalAuthError("invalid_auth_db_path")
        self._expected_origin = _expected_origin_value(expected_origin)
        if not isinstance(additional_origins, (list, tuple)):
            raise LocalAuthError("invalid_additional_origins")
        self._additional_origins = frozenset(map(_additional_origin, additional_origins))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cookie_name):
            raise LocalAuthError("invalid_cookie_name")
        self._path = Path(db_path).absolute()
        self._fernet = _fernet(encryption_key)
        self.cookie_name = cookie_name
        self.secure_cookie = secure_cookie
        self._clock = clock
        self._idle_ttl = idle_ttl
        self._absolute_ttl = absolute_ttl
        self._remembered_ttl = remembered_ttl
        self._assurance_ttl = assurance_ttl
        self._passwords = PasswordHasher()
        self._dummy_hash = self._passwords.hash(secrets.token_urlsafe(32))
        self._throttle_key = hashlib.sha256(encryption_key.encode("ascii") + b"throttle").digest()

    @property
    def db_path(self) -> Path:
        return self._path

    def _keyed_digest(self, value: str) -> str:
        return hmac.new(self._throttle_key, value.encode("utf-8"), hashlib.sha256).hexdigest()

    def _source(self, request: Request) -> str:
        return request.client.host if request.client is not None else "unknown"

    def verify_origin(self, request: Request) -> None:
        origin = request.headers.get("origin", "").rstrip("/")
        if origin != self._expected_origin and origin not in self._additional_origins:
            raise Rejected("request_origin_denied", 403)

    def _connection(self, *, write: bool = False):
        return _open_db(self._path, write=write)

    def health(self) -> None:
        try:
            with self._connection(write=False) as connection:
                connection.execute("SELECT principal_id FROM accounts LIMIT 1").fetchone()
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("service_unavailable", 503) from None

    def session_limits(self) -> dict[str, int]:
        """Expose only the effective, non-secret session lifetimes."""
        return {
            "idle_timeout_seconds": int(self._idle_ttl.total_seconds()),
            "maximum_session_seconds": int(self._absolute_ttl.total_seconds()),
            "remembered_session_seconds": int(self._remembered_ttl.total_seconds()),
        }

    def standing_authority_active(
        self,
        principal_id: str,
        conversation_id: str,
        binding_revision: int,
    ) -> bool:
        """Read durable account/binding authority without renewing or touching sessions."""
        try:
            with self._connection(write=False) as connection:
                row = connection.execute(
                    "SELECT active, conversation_id, binding_revision "
                    "FROM accounts WHERE principal_id = ?",
                    (principal_id,),
                ).fetchone()
                if row is None or not row["active"]:
                    return False
                return (
                    row["conversation_id"] == conversation_id
                    and row["binding_revision"] == binding_revision
                )
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("responsibility_authority_unavailable", 503) from None

    def notification_session_active(
        self,
        token_hash: str,
        principal_id: str,
        conversation_id: str,
        binding_revision: int,
    ) -> bool:
        """Read current authority for push without retaining a token or refreshing expiry."""
        if not re.fullmatch(r"[a-f0-9]{64}", token_hash):
            return False
        now = _utc_ts(self._clock())
        try:
            with self._connection(write=False) as connection:
                row = connection.execute(
                    "SELECT a.conversation_id, a.binding_revision "
                    "FROM sessions s JOIN accounts a USING(principal_id) "
                    "WHERE s.token_hash = ? AND s.principal_id = ? AND a.active = 1 "
                    "AND s.revoked_at IS NULL AND s.idle_expires_at > ? AND s.absolute_expires_at > ?",
                    (token_hash, principal_id, now, now),
                ).fetchone()
                if row is None:
                    return False
                return (
                    row["conversation_id"] == conversation_id
                    and row["binding_revision"] == binding_revision
                )
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None

    def management_role(self, session: LocalSession) -> str:
        """Read the current actor role; never trust a role saved in the browser."""
        now = _utc_ts(self._clock())
        try:
            with self._connection(write=False) as connection:
                row = connection.execute(
                    "SELECT a.role FROM accounts a JOIN sessions s USING(principal_id) "
                    "WHERE s.token_hash = ? AND s.principal_id = ? "
                    "AND a.active = 1 AND s.revoked_at IS NULL "
                    "AND s.idle_expires_at > ? AND s.absolute_expires_at > ?",
                    (_digest(session.token), session.principal_id, now, now),
                ).fetchone()
                if row is None:
                    raise Rejected("authentication_required", 401)
                if row["role"] not in {"admin", "operator", "viewer"}:
                    raise Rejected("management_access_required", 403)
                return row["role"]
        except Rejected:
            raise
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None

    def _csrf(self, token: str) -> str:
        # Stable for this session, so opening another tab does not invalidate
        # an in-flight command in the original tab. The cookie alone is never
        # accepted as CSRF proof.
        return self._keyed_digest("csrf:" + token)

    def _totp_counter(self, credential, totp_code: str, now: datetime) -> int | None:
        try:
            ciphertext = credential["totp_secret_ciphertext"]
            if ciphertext is None:
                return None
            secret = self._fernet.decrypt(bytes(ciphertext))
            totp = pyotp.TOTP(secret.decode("ascii"))
            current = int(now.timestamp()) // totp.interval
            last = credential["last_totp_counter"]
            matches = [
                candidate
                for candidate in range(current - 1, current + 2)
                if (last is None or candidate > last)
                and hmac.compare_digest(totp.at(candidate * totp.interval), totp_code)
            ]
            return max(matches) if matches else None
        except (InvalidToken, ValueError):
            return None

    def _verify_credentials(
        self,
        connection: sqlite3.Connection,
        username: str,
        password: str,
        totp_code: str,
        source: str,
        now: datetime,
    ):
        try:
            normalized = _username(username)
        except LocalAuthError:
            normalized = "invalid"
        if not isinstance(password, str) or len(password) > 1024 or not isinstance(totp_code, str):
            raise Rejected("invalid_credentials", 401)
        now_ts = _utc_ts(now)
        username_hash = self._keyed_digest(normalized)
        source_hash = self._keyed_digest(source)
        throttle = connection.execute(
            "SELECT * FROM login_throttles WHERE username_hash = ? AND source_hash = ?",
            (username_hash, source_hash),
        ).fetchone()
        if throttle and throttle["locked_until"] is not None and throttle["locked_until"] > now_ts:
            raise Rejected("invalid_credentials", 401)
        credential = connection.execute(
            "SELECT * FROM accounts WHERE username = ?",
            (normalized,),
        ).fetchone()
        encoded = credential["password_hash"] if credential else self._dummy_hash
        password_ok = False
        try:
            password_ok = self._passwords.verify(encoded, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            pass

        totp_ok = False
        counter = None
        if credential and credential["active"] and password_ok:
            if credential["totp_required"]:
                if re.fullmatch(r"\d{6}", totp_code, re.ASCII):
                    counter = self._totp_counter(credential, totp_code, now)
                    totp_ok = counter is not None
            else:
                totp_ok = True

        if not credential or not credential["active"] or not password_ok or not totp_ok:
            self._record_failure(connection, username_hash, source_hash, throttle, now_ts)
            if connection.in_transaction:
                connection.execute("COMMIT")  # Authentication failures must retain their throttle.
            raise Rejected("invalid_credentials", 401)

        connection.execute(
            "DELETE FROM login_throttles WHERE username_hash = ? AND source_hash = ?",
            (username_hash, source_hash),
        )
        if self._passwords.check_needs_rehash(encoded):
            connection.execute(
                "UPDATE accounts SET password_hash = ?, updated_at = ? WHERE principal_id = ?",
                (self._passwords.hash(password), now_ts, credential["principal_id"]),
            )
        if counter is not None:
            connection.execute(
                "UPDATE accounts SET last_totp_counter = ? WHERE principal_id = ?",
                (counter, credential["principal_id"]),
            )
        return credential

    def login(
        self,
        username: str,
        password: str,
        totp_code: str,
        source: str,
        *,
        expected_principal: str | None = None,
        remember_browser: bool = False,
    ) -> LocalSession:
        now = self._clock()
        now_ts = _utc_ts(now)
        try:
            with self._connection(write=True) as connection:
                credential = self._verify_credentials(connection, username, password, totp_code, source, now)
                if expected_principal is not None and credential["principal_id"] != expected_principal:
                    raise Rejected("identity_binding_denied", 403)
                token = secrets.token_urlsafe(32)
                csrf = self._csrf(token)
                assurance_until = now + self._assurance_ttl
                session_ttl = self._remembered_ttl if remember_browser else self._absolute_ttl
                idle_ttl = self._remembered_ttl if remember_browser else self._idle_ttl
                idle_expires = now + idle_ttl
                absolute_expires = now + session_ttl
                connection.execute(
                    "INSERT INTO sessions("
                    "token_hash,principal_id,csrf_hash,created_at,last_seen_at,"
                    "idle_expires_at,absolute_expires_at,assurance_until,remembered,revoked_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                    (
                        _digest(token),
                        credential["principal_id"],
                        _digest(csrf),
                        now_ts,
                        now_ts,
                        _utc_ts(idle_expires),
                        _utc_ts(absolute_expires),
                        _utc_ts(assurance_until),
                        1 if remember_browser else 0,
                    ),
                )
                return LocalSession(
                    token=token,
                    csrf_token=csrf,
                    principal_id=credential["principal_id"],
                    username=credential["username"],
                    assurance_until=assurance_until,
                    conversation_id=credential["conversation_id"],
                    binding_revision=credential["binding_revision"],
                    project_id=credential["project_id"],
                    expires_at=min(idle_expires, absolute_expires),
                )
        except Rejected:
            raise
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None

    def reauthenticate(self, request: Request, password: str, totp_code: str) -> LocalSession:
        session = self.session(request)  # Enforces current cookie, origin and CSRF.
        now = self._clock()
        now_ts = _utc_ts(now)
        try:
            with self._connection(write=True) as connection:
                credential = self._verify_credentials(
                    connection, session.username, password, totp_code, self._source(request), now,
                )
                if credential["principal_id"] != session.principal_id:
                    raise Rejected("authentication_required", 401)
                until = now + self._assurance_ttl
                cursor = connection.execute(
                    "UPDATE sessions SET assurance_until = ? "
                    "WHERE token_hash = ? AND principal_id = ? AND revoked_at IS NULL "
                    "AND idle_expires_at > ? AND absolute_expires_at > ?",
                    (_utc_ts(until), _digest(session.token), session.principal_id, now_ts, now_ts),
                )
                if cursor.rowcount != 1:
                    raise Rejected("authentication_required", 401)
                return replace(session, assurance_until=until)
        except Rejected:
            raise
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None

    def _record_failure(
        self,
        connection: sqlite3.Connection,
        username_hash: str,
        source_hash: str,
        row,
        now_ts: float,
    ) -> None:
        window_seconds = 15 * 60
        failures = 1
        started = now_ts
        if row and row["window_started_at"] + window_seconds > now_ts:
            failures = row["failures"] + 1
            started = row["window_started_at"]
        locked = now_ts + 5 * 60 if failures >= 5 else None
        connection.execute(
            "INSERT INTO login_throttles(username_hash,source_hash,window_started_at,failures,locked_until) "
            "VALUES (?,?,?,?,?) "
            "ON CONFLICT (username_hash,source_hash) DO UPDATE SET "
            "window_started_at=excluded.window_started_at,"
            "failures=excluded.failures,"
            "locked_until=excluded.locked_until",
            (username_hash, source_hash, started, failures, locked),
        )

    def session(self, request: Request) -> LocalSession:
        token = request.cookies.get(self.cookie_name, "")
        if not token or len(token) > 128:
            raise Rejected("authentication_required", 401)
        now = self._clock()
        now_ts = _utc_ts(now)
        try:
            with self._connection(write=True) as connection:
                row = connection.execute(
                    "SELECT s.*, a.username, a.active, a.conversation_id, a.binding_revision, a.project_id "
                    "FROM sessions s JOIN accounts a USING(principal_id) WHERE s.token_hash = ?",
                    (_digest(token),),
                ).fetchone()
                if (
                    row is None
                    or not row["active"]
                    or row["revoked_at"] is not None
                    or row["idle_expires_at"] <= now_ts
                    or row["absolute_expires_at"] <= now_ts
                ):
                    raise Rejected("authentication_required", 401)
                if request.method in _UNSAFE_METHODS:
                    self.verify_origin(request)
                    supplied = request.headers.get("x-radhouse-csrf", "")
                    if not supplied or not hmac.compare_digest(_digest(supplied), row["csrf_hash"]):
                        raise Rejected("csrf_denied", 403)
                idle_ttl = self._remembered_ttl if row["remembered"] else self._idle_ttl
                absolute_expires = _from_ts(row["absolute_expires_at"])
                idle_expires = min(now + idle_ttl, absolute_expires)
                connection.execute(
                    "UPDATE sessions SET last_seen_at = ?, idle_expires_at = ? WHERE token_hash = ?",
                    (now_ts, _utc_ts(idle_expires), row["token_hash"]),
                )
                csrf = request.headers.get("x-radhouse-csrf", "")
                return LocalSession(
                    token=token,
                    csrf_token=csrf,
                    principal_id=row["principal_id"],
                    username=row["username"],
                    assurance_until=_from_ts(row["assurance_until"]),
                    conversation_id=row["conversation_id"],
                    binding_revision=row["binding_revision"],
                    project_id=row["project_id"],
                    expires_at=idle_expires,
                )
        except Rejected:
            raise
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None

    def refresh(self, request: Request) -> LocalSession:
        session = self.session(request)
        csrf = self._csrf(session.token)
        try:
            with self._connection(write=True) as connection:
                cursor = connection.execute(
                    "UPDATE sessions SET csrf_hash = ? WHERE token_hash = ? AND revoked_at IS NULL",
                    (_digest(csrf), _digest(session.token)),
                )
                if cursor.rowcount != 1:
                    raise Rejected("authentication_required", 401)
        except Rejected:
            raise
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None
        return replace(session, csrf_token=csrf)

    def auth_context(self, request: Request) -> AuthContext:
        session = self.session(request)
        return AuthContext(
            session.principal_id,
            "radhouse",
            session.username,
            session.assurance_until,
        )

    def revoke(self, request: Request) -> None:
        session = self.session(request)
        now_ts = _utc_ts(self._clock())
        try:
            with self._connection(write=True) as connection:
                connection.execute(
                    "UPDATE sessions SET revoked_at = ? WHERE token_hash = ?",
                    (now_ts, _digest(session.token)),
                )
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None
