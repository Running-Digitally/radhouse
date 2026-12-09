"""Tests for chat/main.py push app_id forwarding and secure_cookie enforcement."""
from __future__ import annotations

import json
from types import SimpleNamespace

from cryptography.fernet import Fernet
from fastapi import FastAPI
import pytest

from radhouse.auth.local import provision_local_user
from radhouse.chat import main
from radhouse.chat.push_fcm import DEFAULT_APP_ID
from radhouse.chat.store import ChatStore


def _dummy_credentials_file(tmp_path):
    creds = tmp_path / "fcm-service-account.json"
    creds.write_text(
        json.dumps({
            "type": "service_account",
            "project_id": "synthetic-project",
            "private_key_id": "synthetic-key-id",
            "private_key": "synthetic-private-key-placeholder",
            "client_email": "push@synthetic-project.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        }),
        encoding="utf-8",
    )
    creds.chmod(0o600)
    return creds


def test_configure_push_forwards_optional_app_id_and_defaults_cleanly(tmp_path, monkeypatch):
    app = FastAPI()
    store = ChatStore(tmp_path / "chat.sqlite3")
    service = SimpleNamespace(store=store, owner_id="owner", authorize=lambda s: s.principal_id)
    auth = SimpleNamespace(session=lambda _r: None, notification_session_active=lambda *_: True)
    creds_path = _dummy_credentials_file(tmp_path)
    closed = []

    class FakeToken:
        def __init__(self, path, project_id, proxy_url=None):
            self.path = path
            self.project_id = project_id
            self.proxy_url = proxy_url

        def __call__(self):
            return "synthetic-token"

        def close(self):
            closed.append("token")

    monkeypatch.setattr("radhouse.chat.push_credentials.GooglePushToken", FakeToken)
    monkeypatch.setattr("radhouse.chat.push_routes.install_push", lambda *_args: None)

    base_push = {
        "project_id": "synthetic-project",
        "credentials_path": str(creds_path),
        "database_path": str(tmp_path / "push.sqlite3"),
        "encryption_key": Fernet.generate_key().decode("ascii"),
    }

    # Explicit custom app_id is permitted and forwarded to FCMSender.
    resources = main._configure_push(
        {"push": {**base_push, "app_id": "org.example.radhouse_mobile"}},
        app,
        auth,
        service,
    )
    try:
        sender = resources[0]
        assert sender.app_id == "org.example.radhouse_mobile"
    finally:
        for res in resources:
            res.close()

    # Omitted app_id defaults cleanly to DEFAULT_APP_ID.
    default_resources = main._configure_push({"push": base_push}, app, auth, service)
    try:
        assert default_resources[0].app_id == DEFAULT_APP_ID
    finally:
        for res in default_resources:
            res.close()

    # Invalid app_id fails closed and closes credentials cleanly.
    closed.clear()
    with pytest.raises(ValueError, match="invalid_push_app_id"):
        main._configure_push(
            {"push": {**base_push, "app_id": "not a valid bundle id"}},
            app,
            auth,
            service,
        )
    assert closed == ["token"]

    # Empty or non-string app_id or unknown key rejected by config validation.
    with pytest.raises(ValueError, match="invalid_push_config"):
        main._configure_push({"push": {**base_push, "app_id": ""}}, app, auth, service)
    with pytest.raises(ValueError, match="invalid_push_config"):
        main._configure_push({"push": {**base_push, "unknown_key": "value"}}, app, auth, service)


@pytest.mark.parametrize(
    "origin,additional_origins",
    [
        ("https://radhouse.example.test", []),
        ("http://127.0.0.1:8090", ["https://radhouse.example.test"]),
    ],
)
def test_app_factory_rejects_insecure_cookie_for_https_or_additional_origins(
    tmp_path, monkeypatch, origin, additional_origins
):
    auth_db = tmp_path / "auth.sqlite3"
    key = Fernet.generate_key().decode("ascii")
    provision_local_user(
        auth_db,
        encryption_key=key,
        principal_id="owner",
        username="owner",
        role="admin",
        password="synthetic-factory-cookie-pass",
        totp_required=False,
    )
    cfg = {
        "auth_db_path": str(auth_db),
        "auth_encryption_key": key,
        "origin": origin,
        "owner_id": "owner",
        "hermes_endpoint": "http://127.0.0.1:8642",
        "hermes_bearer": "synthetic-hermes-token",
        "transcript_path": str(tmp_path / "chat.sqlite3"),
        "secure_cookie": False,
    }
    if additional_origins:
        cfg["additional_origins"] = additional_origins
    cfg_path = tmp_path / "chat.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cfg_path.chmod(0o600)
    monkeypatch.setenv("RADHOUSE_CHAT_CONFIG", str(cfg_path))

    with pytest.raises(ValueError, match="secure_cookie_required"):
        main.app_factory()
