"""Private 0600 SQLite LocalAuthService, init-owner CLI, and route hook tests."""
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
import stat
from types import SimpleNamespace
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pyotp
import pytest

from radhouse.auth.local import LocalAuthError, LocalAuthService, provision_local_user
from radhouse.chat import __main__ as chat_cli
from radhouse.chat.app import create_app
from radhouse.chat.service import ChatService
from radhouse.chat.store import ChatStore
from radhouse.chat.types import Rejected
from tests.test_minimal_chat import SyntheticHermes


def _chat_service(tmp_path, owner_id: str):
    hermes = SyntheticHermes()
    service = ChatService(ChatStore(tmp_path / "chat.sqlite3"), hermes.client, owner_id=owner_id)
    return service, hermes


def test_local_login_requires_password_totp_origin_and_session_csrf(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    principal = f"pilot-{uuid4().hex[:12]}"
    project = f"project-{uuid4().hex[:12]}"
    password = "correct horse battery staple"
    totp_secret = pyotp.random_base32()
    key = Fernet.generate_key().decode("ascii")
    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id=principal,
        username=principal,
        role="admin",
        password=password,
        totp_secret=totp_secret,
        project_id=project,
        now=now,
    )
    assert stat.S_IMODE(db_path.lstat().st_mode) == 0o600

    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    service, hermes = _chat_service(tmp_path, principal)
    try:
        app = create_app(auth, service)
        code = pyotp.TOTP(totp_secret).at(now)
        for _ in range(5):
            with pytest.raises(Rejected, match="invalid_credentials"):
                auth.login(principal, "wrong password", code, "brute-source")
        with pytest.raises(Rejected, match="invalid_credentials"):
            auth.login(principal, password, code, "brute-source")

        with TestClient(app, base_url="https://radhouse.test") as client:
            denied = client.post(
                "/auth/login",
                headers={"Origin": "https://radhouse.test"},
                json={"username": principal, "password": "wrong password", "totp_code": code},
            )
            assert denied.status_code == 401
            assert denied.json() == {"error": "invalid_credentials"}
            assert auth.cookie_name not in client.cookies

            login = client.post(
                "/auth/login",
                headers={"Origin": "https://radhouse.test"},
                json={"username": principal, "password": password, "totp_code": code},
            )
            assert login.status_code == 200
            assert "default-src 'self'" in login.headers["content-security-policy"]
            assert login.json()["username"] == principal
            cookie = login.headers["set-cookie"].lower()
            assert "httponly" in cookie
            assert "secure" in cookie
            assert "samesite=strict" in cookie

            refreshed = client.get("/auth/session")
            assert refreshed.status_code == 200
            csrf = refreshed.json()["csrf_token"]
            missing_csrf = client.post(
                "/auth/logout",
                headers={"Origin": "https://radhouse.test"},
            )
            assert missing_csrf.status_code == 403
            logout = client.post(
                "/auth/logout",
                headers={"Origin": "https://radhouse.test", "X-Radhouse-CSRF": csrf},
            )
            assert logout.status_code == 204
            assert client.get("/auth/session").status_code == 401

            replay = client.post(
                "/auth/login",
                headers={"Origin": "https://radhouse.test"},
                json={"username": principal, "password": password, "totp_code": code},
            )
            assert replay.status_code == 401

        with sqlite3.connect(db_path) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT totp_secret_ciphertext FROM accounts WHERE principal_id = ?",
                (principal,),
            ).fetchone()
        assert row is not None
        assert totp_secret.encode("ascii") not in bytes(row["totp_secret_ciphertext"])
    finally:
        hermes.client.close()


def test_remembered_browser_extends_session_but_not_fresh_assurance(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    principal = f"remembered-{uuid4().hex[:10]}"
    project = f"project-{uuid4().hex[:10]}"
    password = "synthetic remembered browser password"
    secret = pyotp.random_base32()
    key = Fernet.generate_key().decode("ascii")
    now = datetime(2026, 9, 21, 12, 0, tzinfo=timezone.utc)
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id=principal,
        username=principal,
        role="admin",
        password=password,
        totp_secret=secret,
        project_id=project,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    service, hermes = _chat_service(tmp_path, principal)
    try:
        app = create_app(auth, service)
        with TestClient(app, base_url="https://radhouse.test") as client:
            response = client.post(
                "/auth/login",
                headers={"Origin": "https://radhouse.test"},
                json={
                    "username": principal,
                    "password": password,
                    "totp_code": pyotp.TOTP(secret).at(now),
                    "remember_browser": True,
                },
            )
            assert response.status_code == 200
            assert "max-age=2592000" in response.headers["set-cookie"].lower()
        with sqlite3.connect(db_path) as connection:
            connection.row_factory = sqlite3.Row
            session = connection.execute(
                "SELECT remembered, idle_expires_at, absolute_expires_at, assurance_until "
                "FROM sessions WHERE principal_id = ?",
                (principal,),
            ).fetchone()
        assert session["remembered"] == 1
        assert datetime.fromtimestamp(session["idle_expires_at"], tz=timezone.utc) == now + timedelta(days=30)
        assert datetime.fromtimestamp(session["absolute_expires_at"], tz=timezone.utc) == now + timedelta(days=30)
        assert datetime.fromtimestamp(session["assurance_until"], tz=timezone.utc) == now + timedelta(minutes=10)
    finally:
        hermes.client.close()


def test_optional_totp_disabled_account_and_custody_checks(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    now = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="devowner",
        username="devowner",
        role="admin",
        password="synthetic local dev password",
        totp_required=False,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="http://127.0.0.1:8090",
        secure_cookie=False,
        clock=lambda: now,
    )
    auth.health()
    session = auth.login("devowner", "synthetic local dev password", "", "127.0.0.1")
    assert session.principal_id == "devowner"

    # Reject non-private mode and foreign schema version cleanly.
    db_path.chmod(0o644)
    with pytest.raises(Rejected, match="service_unavailable"):
        auth.health()
    db_path.chmod(0o600)
    auth.health()

    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version = 99")
    with pytest.raises(Rejected, match="service_unavailable"):
        auth.health()

    # Reject non-loopback HTTP expected origin.
    with pytest.raises(LocalAuthError, match="invalid_expected_origin"):
        LocalAuthService(db_path, encryption_key=key, expected_origin="http://example.test")


def test_init_owner_cli_creates_private_auth_db_and_config(tmp_path, capsys):
    state = tmp_path / "state"
    password = "synthetic-bootstrap-owner-pass"
    code = chat_cli.main([
        "init-owner",
        "--state-dir", str(state),
        "--username", "alice",
        "--password", password,
        "--origin", "http://127.0.0.1:8090",
        "--hermes-endpoint", "http://127.0.0.1:8642",
        "--sidecar-endpoint", "http://127.0.0.1:8643",
        "--json",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "initialized"
    assert payload["username"] == "alice"
    assert payload["totp_required"] is True
    assert payload["otpauth_uri"].startswith("otpauth://totp/Radhouse:alice?")

    auth_db = state / "auth.sqlite3"
    config_path = state / "chat.json"
    assert stat.S_IMODE(state.lstat().st_mode) == 0o700
    assert stat.S_IMODE(auth_db.lstat().st_mode) == 0o600
    assert stat.S_IMODE(config_path.lstat().st_mode) == 0o600

    config = json.loads(config_path.read_text(encoding="utf-8"))
    assert config["auth_db_path"] == str(auth_db)
    assert config["sidecar_endpoint"] == "http://127.0.0.1:8643"
    assert config["secure_cookie"] is False

    # Existing config cannot be overwritten without --force.
    assert chat_cli.main([
        "init-owner",
        "--state-dir", str(state),
        "--username", "alice",
        "--password", password,
    ]) == 2

    # Provisioned account logs in with password + generated TOTP secret.
    now = datetime.now(timezone.utc)
    auth = LocalAuthService(
        auth_db,
        encryption_key=config["auth_encryption_key"],
        expected_origin=config["origin"],
        secure_cookie=False,
        clock=lambda: now,
    )
    auth.health()
    session = auth.login("alice", password, pyotp.TOTP(payload["totp_secret"]).at(now), "127.0.0.1")
    assert session.principal_id == "alice"


def test_app_route_hooks_for_browser_reset_stop_and_events(tmp_path):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    secret = pyotp.random_base32()
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="alice",
        username="alice",
        role="admin",
        password="synthetic-route-hook-password",
        totp_secret=secret,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="http://127.0.0.1",
        secure_cookie=False,
        clock=lambda: now,
    )
    service, hermes = _chat_service(tmp_path, "alice")
    reset_calls = []

    class StubBrowser:
        control_enabled = True
        streaming_enabled = False
        files = None

        def binding(self, _session, _tab):
            return None

        def reset(self, session, tab, values):
            reset_calls.append((session.principal_id, tab, values))
            return {"state": "idle", "profile_reset": True}

    service.stop = lambda owner, req_id: {"request_id": req_id, "owner": owner, "stopped": True}
    service.stream_events = lambda _owner, _req_id: iter(["data: {\"type\":\"done\"}\n\n"])
    try:
        app = create_app(auth, service, browser=StubBrowser())
        with TestClient(app, base_url="http://127.0.0.1") as client:
            login = client.post(
                "/auth/login",
                headers={"Origin": "http://127.0.0.1"},
                json={
                    "username": "alice",
                    "password": "synthetic-route-hook-password",
                    "totp_code": pyotp.TOTP(secret).at(now),
                },
            )
            assert login.status_code == 200
            csrf = login.json()["csrf_token"]
            headers = {
                "Origin": "http://127.0.0.1",
                "X-Radhouse-CSRF": csrf,
                "X-Radhouse-Browser-Tab": "tab-1",
            }
            reset = client.post("/chat/browser/reset", headers=headers, json={})
            assert reset.status_code == 200
            assert reset.json() == {"state": "idle", "profile_reset": True}
            assert reset_calls == [("alice", "tab-1", {})]

            req_id = str(uuid4())
            stopped = client.post(f"/chat/messages/{req_id}/stop", headers=headers)
            assert stopped.status_code == 200
            assert stopped.json() == {"request_id": req_id, "owner": "alice", "stopped": True}

            events = client.get(f"/chat/messages/{req_id}/events")
            assert events.status_code == 200
            assert events.headers["content-type"].startswith("text/event-stream")
            assert '"type":"done"' in events.text
    finally:
        hermes.client.close()
