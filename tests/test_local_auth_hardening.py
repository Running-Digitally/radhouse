"""Hardening tests for LocalAuthService: WAL/0600, Argon2id outside write locks, debounce, TEXT/BLOB TOTP, origin/cookie."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import sqlite3
import stat

from cryptography.fernet import Fernet
import pyotp
import pytest
from starlette.requests import Request

from radhouse.auth import local
from radhouse.auth.local import LocalAuthError, LocalAuthService, initialize_auth_db, provision_local_user
from radhouse.chat.types import Rejected


def _make_request(
    *,
    token: str,
    origin: str = "https://radhouse.test",
    csrf: str | None = None,
    method: str = "GET",
) -> Request:
    headers = [(b"cookie", f"radhouse_session={token}".encode("utf-8"))]
    if origin is not None:
        headers.append((b"origin", origin.encode("utf-8")))
    if csrf is not None:
        headers.append((b"x-radhouse-csrf", csrf.encode("utf-8")))
    return Request({"type": "http", "method": method, "headers": headers})


def test_wal_mode_synchronous_normal_and_private_sidecar_permissions(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="owner",
        username="owner",
        role="admin",
        password="synthetic-wal-mode-password",
        totp_required=False,
    )
    assert stat.S_IMODE(db_path.lstat().st_mode) == 0o600

    with local._open_db(db_path, write=False) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        # synchronous = NORMAL is 1 in SQLite.
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                assert stat.S_IMODE(sidecar.lstat().st_mode) == 0o600

    # Symlinked -wal sidecar must fail closed.
    wal = db_path.with_name(db_path.name + "-wal")
    decoy = tmp_path / "decoy"
    decoy.write_text("decoy")
    wal.unlink(missing_ok=True)
    wal.symlink_to(decoy)
    with pytest.raises(LocalAuthError, match="auth_store_requires_private_regular_file"):
        initialize_auth_db(db_path)


def test_argon2_verify_and_hash_execute_outside_write_transactions(tmp_path, monkeypatch):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="owner",
        username="owner",
        role="admin",
        password="synthetic-argon2-outside-tx-pass",
        totp_required=False,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    active_write = {"count": 0}
    real_conn = auth._connection

    @contextmanager
    def tracked_connection(*, write: bool = False):
        if write:
            active_write["count"] += 1
        try:
            with real_conn(write=write) as conn:
                yield conn
        finally:
            if write:
                active_write["count"] -= 1

    verify_write_depth = []
    hash_write_depth = []
    real_hasher = auth._passwords

    class TrackedHasher:
        def verify(self, encoded, pw):
            verify_write_depth.append(active_write["count"])
            return real_hasher.verify(encoded, pw)

        def hash(self, pw):
            hash_write_depth.append(active_write["count"])
            return real_hasher.hash(pw)

        def check_needs_rehash(self, _encoded):
            return True

    monkeypatch.setattr(auth, "_connection", tracked_connection)
    monkeypatch.setattr(auth, "_passwords", TrackedHasher())

    session = auth.login("owner", "synthetic-argon2-outside-tx-pass", "", "127.0.0.1")
    assert session.principal_id == "owner"
    assert verify_write_depth == [0]
    assert hash_write_depth == [0]

    # Also verify reauthenticate runs Argon2 outside write tx.
    reauth_req = _make_request(token=session.token, csrf=session.csrf_token, method="POST")
    auth.reauthenticate(reauth_req, "synthetic-argon2-outside-tx-pass", "")
    assert verify_write_depth == [0, 0]
    assert hash_write_depth == [0, 0]


def test_last_seen_debounce_and_single_write_lock_on_refresh(tmp_path, monkeypatch):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    current = {"now": datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)}
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="owner",
        username="owner",
        role="admin",
        password="synthetic-debounce-password",
        totp_required=False,
        now=current["now"],
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: current["now"],
    )
    session = auth.login("owner", "synthetic-debounce-password", "", "127.0.0.1")

    write_calls = []
    real_conn = auth._connection

    @contextmanager
    def tracked_connection(*, write: bool = False):
        if write:
            write_calls.append("write")
        with real_conn(write=write) as conn:
            yield conn

    monkeypatch.setattr(auth, "_connection", tracked_connection)

    # Within 60s window: session() and refresh() perform ZERO write transactions.
    current["now"] += timedelta(seconds=30)
    req = _make_request(token=session.token)
    auth.session(req)
    refreshed = auth.refresh(req)
    assert refreshed.csrf_token == session.csrf_token
    assert write_calls == []

    # After >60s: refresh() performs at most ONE write transaction (never two!).
    current["now"] += timedelta(seconds=35)
    refreshed_stale = auth.refresh(req)
    assert refreshed_stale.csrf_token == session.csrf_token
    assert len(write_calls) == 1

    # Immediate follow-up session() within new 60s window: ZERO writes.
    current["now"] += timedelta(seconds=10)
    auth.session(req)
    assert len(write_calls) == 1

    # Another >60s gap: session() performs ONE write transaction and updates last_seen_at.
    current["now"] += timedelta(seconds=65)
    auth.session(req)
    assert len(write_calls) == 2
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT last_seen_at FROM sessions WHERE principal_id = 'owner'").fetchone()
    assert row[0] == current["now"].timestamp()


def test_totp_counter_accepts_both_text_and_blob_and_fails_closed_on_bad_types():
    key = Fernet.generate_key().decode("ascii")
    secret = pyotp.random_base32()
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    code = pyotp.TOTP(secret).at(now)
    ct_bytes = Fernet(key.encode("ascii")).encrypt(secret.encode("ascii"))
    ct_text = ct_bytes.decode("ascii")

    service = LocalAuthService.__new__(LocalAuthService)
    service._fernet = Fernet(key.encode("ascii"))
    expected = int(now.timestamp()) // 30

    assert service._totp_counter({"totp_secret_ciphertext": ct_bytes, "last_totp_counter": None}, code, now) == expected
    assert service._totp_counter({"totp_secret_ciphertext": ct_text, "last_totp_counter": None}, code, now) == expected
    # Invalid types and corrupted tokens fail closed without raising TypeError.
    assert service._totp_counter({"totp_secret_ciphertext": 12345, "last_totp_counter": None}, code, now) is None
    assert service._totp_counter({"totp_secret_ciphertext": "not-a-fernet-token", "last_totp_counter": None}, code, now) is None
    assert service._totp_counter({"totp_secret_ciphertext": "\u2603", "last_totp_counter": None}, code, now) is None


def test_origin_normalization_ipv6_loopback_and_secure_cookie_enforcement(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")

    # HTTPS expected origin requires secure_cookie=True.
    with pytest.raises(LocalAuthError, match="secure_cookie_required"):
        LocalAuthService(
            db_path,
            encryption_key=key,
            expected_origin="https://radhouse.test",
            secure_cookie=False,
        )

    # Loopback HTTP + non-empty additional_origins requires secure_cookie=True.
    with pytest.raises(LocalAuthError, match="secure_cookie_required"):
        LocalAuthService(
            db_path,
            encryption_key=key,
            expected_origin="http://127.0.0.1:8090",
            additional_origins=["https://app.radhouse.test"],
            secure_cookie=False,
        )

    # IPv6 loopback http://[::1]:port is accepted and scheme/host are lowercased on checks.
    v6_auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="HTTP://[::1]:8090/",
        secure_cookie=False,
    )
    v6_auth.verify_origin(_make_request(token="t", origin="http://[::1]:8090"))
    v6_auth.verify_origin(_make_request(token="t", origin="HTTP://[::1]:8090/"))
    with pytest.raises(Rejected, match="request_origin_denied"):
        v6_auth.verify_origin(_make_request(token="t", origin="http://[::1]:9090"))

    # Mixed-case HTTPS origins normalize cleanly.
    tls_auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="HTTPS://RadHouse.Test:8443/",
        additional_origins=["HTTPS://App.Example.Test"],
        secure_cookie=True,
    )
    tls_auth.verify_origin(_make_request(token="t", origin="https://radhouse.test:8443"))
    tls_auth.verify_origin(_make_request(token="t", origin="HTTPS://APP.EXAMPLE.TEST"))
