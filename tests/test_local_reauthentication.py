"""Stable CSRF across tabs, reauthentication, and future TOTP anti-replay on SQLite."""
from datetime import timedelta
import sqlite3

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pyotp
import pytest

from radhouse.auth.local import LocalAuthService, provision_local_user
from radhouse.chat.app import create_app
from radhouse.chat.service import ChatService
from radhouse.chat.store import ChatStore
from tests.test_minimal_chat import SyntheticHermes


@pytest.fixture
def local_client(tmp_path, clock):
    db_path = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode()
    secret = pyotp.random_base32()
    password = "synthetic-password-for-tests-only"
    provision_local_user(
        db_path,
        encryption_key=key,
        principal_id="alice",
        username="alice",
        role="operator",
        password=password,
        totp_secret=secret,
        project_id="personal-alice",
        now=clock(),
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=clock,
    )
    hermes = SyntheticHermes()
    service = ChatService(ChatStore(tmp_path / "chat.sqlite3"), hermes.client, owner_id="alice")
    try:
        with TestClient(create_app(auth, service), base_url="https://radhouse.test") as client:
            yield client, auth, pyotp.TOTP(secret), password
    finally:
        hermes.client.close()


def login(client, password, code):
    return client.post(
        "/auth/login",
        headers={"Origin": "https://radhouse.test"},
        json={"username": "alice", "password": password, "totp_code": code},
    )


def test_multiple_tabs_share_stable_csrf_and_reauthenticate_existing_session(local_client, clock):
    client, auth, totp, password = local_client
    response = login(client, password, totp.at(clock()))
    assert response.status_code == 200
    token = client.cookies[auth.cookie_name]
    csrf = response.json()["csrf_token"]
    assert client.get("/auth/session").json()["csrf_token"] == csrf
    assert client.get("/auth/session").json()["csrf_token"] == csrf
    with sqlite3.connect(auth.db_path) as db:
        before_assurance = db.execute(
            "SELECT assurance_until FROM sessions WHERE principal_id = 'alice'"
        ).fetchone()[0]
    clock.advance(minutes=11)
    headers = {"Origin": "https://radhouse.test", "X-Radhouse-CSRF": csrf}
    body = {"password": password, "totp_code": totp.at(clock())}
    assert client.post("/auth/reauthenticate", json=body).status_code == 403
    refreshed = client.post("/auth/reauthenticate", json=body, headers=headers)
    assert refreshed.status_code == 200
    assert client.cookies[auth.cookie_name] == token
    with sqlite3.connect(auth.db_path) as db:
        assert db.execute("SELECT count(*) FROM sessions WHERE principal_id = 'alice'").fetchone()[0] == 1
        after_assurance = db.execute(
            "SELECT assurance_until FROM sessions WHERE principal_id = 'alice'"
        ).fetchone()[0]
        assert after_assurance > before_assurance
        db.execute("UPDATE sessions SET revoked_at = ? WHERE principal_id = 'alice'", (clock().timestamp(),))
    clock.advance(seconds=30)
    assert client.post(
        "/auth/reauthenticate",
        json={"password": password, "totp_code": totp.at(clock())},
        headers=headers,
    ).status_code == 401


def test_future_totp_window_cannot_be_replayed_when_clock_advances(local_client, clock):
    client, _auth, totp, password = local_client
    future_code = totp.at(clock() + timedelta(seconds=30))
    assert login(client, password, future_code).status_code == 200
    clock.advance(seconds=30)
    assert login(client, password, future_code).status_code == 401
