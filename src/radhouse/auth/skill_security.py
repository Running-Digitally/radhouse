"""Owner-wide skill-save preference and session-only mobile confirmations."""
import base64
from contextlib import contextmanager
import secrets
import sqlite3

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from .local import LocalAuthError, _digest
from radhouse.chat.types import Rejected


class Preference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    verify: bool | None = None


class DeviceKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    public_key: str = Field(max_length=44)


class Signature(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    signature: str = Field(max_length=88)


def _recent(row, now):
    if row["assurance_until"] <= now:
        raise Rejected("reauthentication_required", 403)


class SkillSecurity:
    def __init__(self, auth):
        self.auth = auth

    @contextmanager
    def _store(self, session):
        try:
            with self.auth._connection(write=True) as db:
                now = self.auth._clock().timestamp()
                token = _digest(session.token)
                row = db.execute(
                    "SELECT s.assurance_until FROM sessions s JOIN accounts a USING(principal_id) "
                    "WHERE s.token_hash=? AND s.principal_id=? AND a.active=1 AND a.role='admin' "
                    "AND a.binding_revision=? AND s.revoked_at IS NULL AND s.idle_expires_at>? "
                    "AND s.absolute_expires_at>?",
                    (token, session.principal_id, session.binding_revision, now, now),
                ).fetchone()
                if row is None:
                    raise Rejected("authentication_required", 401)
                db.execute("CREATE TABLE IF NOT EXISTS skill_confirmation (principal_id TEXT PRIMARY KEY "
                           "REFERENCES accounts(principal_id) ON DELETE CASCADE)")
                db.execute("CREATE TABLE IF NOT EXISTS skill_devices (token TEXT PRIMARY KEY "
                           "REFERENCES sessions(token_hash) ON DELETE CASCADE, public_key BLOB NOT NULL, "
                           "challenge TEXT, expires REAL, confirmed REAL)")
                yield db, row, now, token
        except (LocalAuthError, sqlite3.Error):
            raise Rejected("authentication_unavailable", 503) from None

    def preference(self, session, value=None, *, enforce=False):
        with self._store(session) as (db, row, now, token):
            owner = (session.principal_id,)
            if value is not None:
                _recent(row, now)
                db.execute("INSERT OR IGNORE INTO skill_confirmation VALUES (?)" if value else
                           "DELETE FROM skill_confirmation WHERE principal_id=?", owner)
            verify = db.execute("SELECT 1 FROM skill_confirmation WHERE principal_id=?", owner).fetchone()
            if enforce and verify and not db.execute(
                    "SELECT 1 FROM skill_devices WHERE token=? AND confirmed>?", (token, now)).fetchone():
                _recent(row, now)
            return {"verify": bool(verify)}

    def router(self, authorize):
        router = APIRouter(prefix="/auth/skill-security")

        @router.post("")
        def preference(request: Request, body: Preference):
            return self.preference(authorize(request), body.verify)

        @router.post("/device")
        def enroll(request: Request, body: DeviceKey):
            session = authorize(request)
            with self._store(session) as (db, row, now, token):
                if not body.public_key:
                    db.execute("DELETE FROM skill_devices WHERE token=?", (token,))
                    return {"enabled": False}
                _recent(row, now)
                try:
                    key = base64.b64decode(body.public_key, validate=True)
                    Ed25519PublicKey.from_public_bytes(key)
                except ValueError:
                    raise Rejected("invalid_request", 422) from None
                db.execute("INSERT OR REPLACE INTO skill_devices(token,public_key) VALUES(?,?)", (token, key))
                return {"enabled": True}

        @router.post("/challenge")
        def challenge(request: Request):
            with self._store(authorize(request)) as (db, _, now, token):
                value = secrets.token_urlsafe(32)
                if not db.execute("UPDATE skill_devices SET challenge=?,expires=? WHERE token=?",
                                  (value, now + 90, token)).rowcount:
                    raise Rejected("device_unavailable", 409)
                return {"challenge": value}

        @router.post("/verify")
        def verify(request: Request, body: Signature):
            session = authorize(request)
            with self._store(session) as (db, _, now, token):
                device = db.execute("SELECT * FROM skill_devices WHERE token=? AND expires>?",
                                    (token, now)).fetchone()
                if device is None:
                    raise Rejected("device_unavailable", 409)
                db.execute("UPDATE skill_devices SET challenge=NULL,expires=NULL WHERE token=?", (token,))
                message = "radhouse-skill-v1\n" + request.headers["origin"] + "\n" + device["challenge"]
                try:
                    Ed25519PublicKey.from_public_bytes(device["public_key"]).verify(
                        base64.b64decode(body.signature, validate=True), message.encode())
                except (InvalidSignature, ValueError):
                    return {"verified": False}
                # Deliberately separate from account, plugin and connection authorization.
                db.execute("UPDATE skill_devices SET confirmed=? WHERE token=?",
                           (now + self.auth._assurance_ttl.total_seconds(), token))
                return {"verified": True}
        return router
