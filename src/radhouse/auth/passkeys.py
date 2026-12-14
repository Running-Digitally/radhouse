"""Discoverable, user-verified WebAuthn credentials for one workspace owner."""
from contextlib import contextmanager
import ipaddress
import json
import secrets
import sqlite3
import struct
from urllib.parse import urlsplit

from fido2.server import Fido2Server, reject_cross_origin
from fido2.webauthn import (
    AttestedCredentialData, AuthenticationResponse, RegistrationResponse,
    PublicKeyCredentialRpEntity, PublicKeyCredentialUserEntity,
    ResidentKeyRequirement, UserVerificationRequirement,
)

from .local import LocalAuthError, _digest
from radhouse.chat.types import Rejected


_TTL = 120
_REQUIRED = UserVerificationRequirement.REQUIRED
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS passkeys (
        id BLOB PRIMARY KEY, reference TEXT UNIQUE NOT NULL, origin TEXT NOT NULL,
        principal_id TEXT NOT NULL REFERENCES accounts(principal_id) ON DELETE CASCADE,
        handle BLOB NOT NULL, credential BLOB NOT NULL, counter INTEGER NOT NULL,
        created REAL NOT NULL, last_used REAL)""",
    """CREATE TRIGGER IF NOT EXISTS reset_passkeys AFTER UPDATE OF
        username, totp_secret_ciphertext, totp_required, role, active, project_id,
        conversation_id, binding_revision ON accounts
        BEGIN DELETE FROM passkeys WHERE principal_id=OLD.principal_id; END""",
    """CREATE TABLE IF NOT EXISTS passkey_requests (
        proof TEXT PRIMARY KEY, origin TEXT NOT NULL, purpose TEXT NOT NULL,
        binding TEXT NOT NULL, state TEXT NOT NULL, expires REAL NOT NULL)""",
)


def _deny():
    raise Rejected("passkey_denied", 403)


class Passkeys:
    def __init__(self, auth, owner):
        self.auth = auth
        self.owner = owner
        self.cookie = ("__Host-" if auth.secure_cookie else "") + "radhouse_passkey"

    @contextmanager
    def _store(self):
        try:
            with self.auth._connection(write=True) as db:
                for statement in _SCHEMA:
                    db.execute(statement)
                yield db
        except (sqlite3.Error, LocalAuthError):
            raise Rejected("authentication_unavailable", 503) from None

    def _origin(self, request):
        self.auth.verify_origin(request)
        origin = request.headers["origin"]
        parsed = urlsplit(origin)
        host = parsed.hostname
        if not host or (parsed.scheme != "https" and host != "localhost"):
            _deny()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return origin, Fido2Server(
                PublicKeyCredentialRpEntity(id=host, name="Radhouse"),
                verify_origin=lambda actual: actual == origin,
                verify_top_origin=reject_cross_origin,
                timeout=_TTL * 1000,
            )
        _deny()

    def _account(self, db, session, *, fresh=True):
        # Recheck revocation and assurance under the same lock as enrollment/removal.
        now = self.auth._clock().timestamp()
        account = db.execute(
            "SELECT a.*,s.assurance_until FROM accounts a JOIN sessions s USING(principal_id) "
            "WHERE s.token_hash=? AND a.active=1 AND a.principal_id=? AND a.role='admin' "
            "AND s.revoked_at IS NULL AND s.idle_expires_at>? AND s.absolute_expires_at>?",
            (_digest(session.token), self.owner, now, now),
        ).fetchone()
        if account is None or account["binding_revision"] != session.binding_revision:
            _deny()
        if fresh and account["assurance_until"] <= now:
            raise Rejected("reauthentication_required", 403)
        return account

    def _keys(self, db, origin):
        return db.execute("SELECT * FROM passkeys WHERE principal_id=? AND origin=? ORDER BY created",
                          (self.owner, origin)).fetchall()

    def manage(self, request, session, remove=None):
        origin, _ = self._origin(request)
        with self._store() as db:
            self._account(db, session, fresh=remove is not None)
            if remove is not None:
                if not db.execute("DELETE FROM passkeys WHERE principal_id=? AND origin=? AND reference=?",
                                  (self.owner, origin, remove)).rowcount:
                    _deny()
            return {"keys": [{k: row[k] for k in ("reference", "created", "last_used")}
                             for row in self._keys(db, origin)]}

    def _handle(self, origin):
        # An opaque user handle, stable per account and independent across sites.
        return bytes.fromhex(self.auth._keyed_digest("passkey\0" + origin + "\0" + self.owner))

    def begin(self, request, response, session=None, *, confirm=False):
        origin, server = self._origin(request)
        proof = secrets.token_urlsafe(32)
        now = self.auth._clock().timestamp()
        with self._store() as db:
            if session and not confirm:
                account = self._account(db, session)
                keys = self._keys(db, origin)
                if len(keys) >= 10:
                    raise Rejected("passkey_limit", 409)
                options, state = server.register_begin(
                    PublicKeyCredentialUserEntity(id=self._handle(origin), name=account["username"],
                                                  display_name=account["username"]),
                    credentials=[AttestedCredentialData(row["credential"]) for row in keys],
                    resident_key_requirement=ResidentKeyRequirement.REQUIRED,
                    user_verification=_REQUIRED,
                )
            else:
                if confirm:
                    self._account(db, session, fresh=False)
                options, state = server.authenticate_begin(user_verification=_REQUIRED)
            db.execute("DELETE FROM passkey_requests WHERE expires<=?", (now,))
            if db.execute("SELECT count(*) FROM passkey_requests").fetchone()[0] >= 512:
                raise Rejected("passkey_busy", 429)
            db.execute("INSERT INTO passkey_requests VALUES (?,?,?,?,?,?)", (
                _digest(proof), origin, "confirm" if confirm else "register" if session else "login",
                _digest(session.token) if session else "", json.dumps(state), now + _TTL))
        response.set_cookie(self.cookie, proof, max_age=_TTL, secure=self.auth.secure_cookie,
                            httponly=True, samesite="strict", path="/")
        return dict(options)["publicKey"]

    def _consume(self, request, origin, session, confirm):
        proof = request.cookies.get(self.cookie, "")
        if not proof or len(proof) > 64:
            _deny()
        # Commit consumption before evaluating the proof, including failed attempts.
        with self._store() as db:
            row = db.execute("DELETE FROM passkey_requests WHERE proof=? RETURNING *",
                             (_digest(proof),)).fetchone()
        if (row is None or row["origin"] != origin or row["expires"] <= self.auth._clock().timestamp()
                or row["purpose"] != ("confirm" if confirm else "register" if session else "login")
                or row["binding"] != (_digest(session.token) if session else "")):
            _deny()
        return json.loads(row["state"])

    def finish(self, request, response, result, *, session=None, remember=False, confirm=False):
        origin, server = self._origin(request)
        state = self._consume(request, origin, session, confirm)
        response.delete_cookie(self.cookie, secure=self.auth.secure_cookie, httponly=True, samesite="strict")
        try:
            if len(json.dumps(result)) > 65536 or result.get("type") != "public-key":
                _deny()
            if session and not confirm:
                registration = RegistrationResponse.from_dict(result)
                data = server.register_complete(state, registration)
                key = data.credential_data
                if not key or not key.credential_id or key.credential_id != registration.raw_id:
                    _deny()
                with self._store() as db:
                    self._account(db, session)
                    if len(self._keys(db, origin)) >= 10:
                        _deny()
                    if not db.execute("INSERT OR IGNORE INTO passkeys VALUES (?,?,?,?,?,?,?,?,NULL)", (
                            key.credential_id, secrets.token_urlsafe(16), origin, self.owner,
                            self._handle(origin), bytes(key), data.counter, self.auth._clock().timestamp()
                    )).rowcount:
                        _deny()
                return {"registered": True}
            assertion = AuthenticationResponse.from_dict(result)
            with self._store() as db:
                row = db.execute(
                    "SELECT a.*,p.handle,p.credential,p.counter FROM passkeys p JOIN accounts a USING(principal_id) "
                    "WHERE p.id=? AND p.origin=? AND a.principal_id=? AND a.role='admin' AND a.active=1",
                    (assertion.raw_id, origin, self.owner),
                ).fetchone()
                if row is None or assertion.response.user_handle != row["handle"]:
                    _deny()
                server.authenticate_complete(state, [AttestedCredentialData(row["credential"])], assertion)
                counter = assertion.response.authenticator_data.counter
                if (row["counter"] or counter) and counter <= row["counter"]:
                    _deny()
                now = self.auth._clock()
                db.execute("UPDATE passkeys SET counter=?,last_used=? WHERE id=?",
                           (counter, now.timestamp(), assertion.raw_id))
                if confirm:
                    self._account(db, session, fresh=False)
                    db.execute("UPDATE sessions SET assurance_until=? WHERE token_hash=?",
                               ((now + self.auth._assurance_ttl).timestamp(), _digest(session.token)))
                    return {"verified": True}
                return self.auth.issue_session(db, row, now, remember)
        except Rejected:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError, struct.error):
            _deny()
