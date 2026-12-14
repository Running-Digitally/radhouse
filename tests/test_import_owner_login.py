"""Zero-re-enrollment PostgreSQL -> SQLite owner login migration CLI & import tests."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import io
import json
import stat

from argon2 import PasswordHasher
from cryptography.fernet import Fernet
import pyotp
import pytest

from radhouse.auth.local import LocalAuthError, LocalAuthService, import_owner_login, provision_local_user
from radhouse.chat import __main__ as chat_cli
from radhouse.chat.types import Rejected


def _legacy_credentials():
    key = Fernet.generate_key().decode("ascii")
    password = "synthetic-legacy-postgres-password"
    password_hash = PasswordHasher().hash(password)
    totp_secret = pyotp.random_base32()
    ciphertext = Fernet(key.encode("ascii")).encrypt(totp_secret.encode("ascii"))
    return key, password, password_hash, totp_secret, ciphertext


@pytest.mark.parametrize("encoding", ["pg_hex", "raw_hex", "base64", "base64_wrapped", "utf8_token"])
def test_import_owner_login_supports_all_legacy_postgres_ciphertext_encodings_and_immediate_login(tmp_path, encoding):
    key, password, password_hash, totp_secret, ciphertext = _legacy_credentials()
    if encoding == "pg_hex":
        encoded_ct = "\\x" + ciphertext.hex()
    elif encoding == "raw_hex":
        encoded_ct = ciphertext.hex()
    elif encoding == "base64":
        encoded_ct = base64.b64encode(ciphertext).decode("ascii")
    elif encoding == "base64_wrapped":
        b64 = base64.b64encode(ciphertext).decode("ascii")
        encoded_ct = "\n".join(b64[i:i + 32] for i in range(0, len(b64), 32))
    else:
        encoded_ct = ciphertext.decode("ascii")

    now = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    past_counter = (int(now.timestamp()) // 30) - 2
    export = {
        "actor_id": "owner-pg-1",
        "display_name": "Legacy Owner",
        "username": "LegacyOwner",
        "role": "admin",
        "enabled": True,
        "password_hash": password_hash,
        "totp_secret_ciphertext": encoded_ct,
        "totp_enabled": True,
        "last_totp_counter": past_counter,
        "project_id": "personal-legacy",
        "conversation_id": "personal-legacy:owner-pg-1:radhouse",
        "revision": 3,
    }
    db_path = tmp_path / f"auth-{encoding}.sqlite3"
    summary = import_owner_login(db_path, export, encryption_key=key, now=now)
    assert summary["status"] == "imported"
    assert summary["principal_id"] == "owner-pg-1"
    assert summary["username"] == "legacyowner"
    assert summary["binding_revision"] == 3
    assert summary["key_verified"] is True
    assert stat.S_IMODE(db_path.lstat().st_mode) == 0o600

    # Immediate login with original password + original TOTP works with zero re-enrollment.
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    totp = pyotp.TOTP(totp_secret)
    session = auth.login("legacyowner", password, totp.at(now), "127.0.0.1")
    assert session.principal_id == "owner-pg-1"
    assert session.conversation_id == "personal-legacy:owner-pg-1:radhouse"
    assert session.binding_revision == 3
    assert session.project_id == "personal-legacy"

    # Replaying the same TOTP code is blocked.
    with pytest.raises(Rejected, match="invalid_credentials"):
        auth.login("legacyowner", password, totp.at(now), "127.0.0.1")


def test_import_owner_login_preserves_last_totp_counter_anti_replay(tmp_path):
    key, password, password_hash, totp_secret, ciphertext = _legacy_credentials()
    now = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    current_counter = int(now.timestamp()) // 30
    db_path = tmp_path / "auth.sqlite3"
    import_owner_login(
        db_path,
        {
            "actors": [{"principal_id": "alice", "role": "operator", "active": True}],
            "local_credentials": [{
                "principal_id": "alice",
                "username": "alice",
                "password_hash": password_hash,
                "totp_secret_ciphertext": "\\x" + ciphertext.hex(),
                "last_totp_counter": current_counter,
            }],
            "channel_bindings": [{
                "principal_id": "alice",
                "project_id": "proj-a",
                "conversation_id": "proj-a:alice:radhouse",
                "revision": 2,
            }],
        },
        encryption_key=key,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    totp = pyotp.TOTP(totp_secret)
    # Current counter was already used in legacy Postgres -> rejected!
    with pytest.raises(Rejected, match="invalid_credentials"):
        auth.login("alice", password, totp.at(now), "127.0.0.1")
    # Next counter (+30s) succeeds immediately!
    session = auth.login("alice", password, totp.at(now + timedelta(seconds=30)), "127.0.0.1")
    assert session.principal_id == "alice"
    assert auth.management_role(session) == "operator"


def test_import_owner_login_cli_file_stdin_replace_and_fail_closed_checks(tmp_path, capsys, monkeypatch):
    key, password, password_hash, totp_secret, ciphertext = _legacy_credentials()
    wrong_key = Fernet.generate_key().decode("ascii")
    export = {
        "username": "alice",
        "actor_id": "alice",
        "role": "admin",
        "password_hash": password_hash,
        "totp_secret_ciphertext": "\\x" + ciphertext.hex(),
        "last_totp_counter": None,
        "totp_enabled": True,
        "enabled": True,
    }
    json_file = tmp_path / "owner-export.json"
    json_file.write_text(json.dumps(export), encoding="utf-8")
    state_dir = tmp_path / "state"

    # Wrong key fails closed without creating an imported account.
    assert chat_cli.main([
        "import-owner-login",
        "--json-file", str(json_file),
        "--state-dir", str(state_dir),
        f"--encryption-key={wrong_key}",  # Fernet keys can start with a dash.
    ]) == 2
    assert "totp_ciphertext_key_mismatch" in capsys.readouterr().err

    # Correct key via env var succeeds and never prints secrets.
    monkeypatch.setenv("RADHOUSE_AUTH_ENCRYPTION_KEY", key)
    rc = chat_cli.main([
        "import-owner-login",
        "--json-file", str(json_file),
        "--state-dir", str(state_dir),
        "--json",
    ])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert password_hash not in stdout
    assert ciphertext.decode("ascii") not in stdout
    assert key not in stdout
    summary = json.loads(stdout)
    assert summary["status"] == "imported"
    assert summary["username"] == "alice"
    assert summary["key_verified"] is True

    # Re-importing without --replace fails closed.
    assert chat_cli.main([
        "import-owner-login",
        str(json_file),
        "--state-dir", str(state_dir),
    ]) == 2
    assert "owner_account_already_exists" in capsys.readouterr().err

    # Importing from stdin '-' with --replace and --skip-key-check replaces cleanly.
    monkeypatch.delenv("RADHOUSE_AUTH_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**export, "username": "alice2", "actor_id": "alice2"})))
    rc_replace = chat_cli.main([
        "import-owner-login",
        "-",
        "--state-dir", str(state_dir),
        "--skip-key-check",
        "--replace",
        "--json",
    ])
    assert rc_replace == 0
    replaced = json.loads(capsys.readouterr().out)
    assert replaced["username"] == "alice2"
    assert replaced["key_verified"] is False

    # Replaced account logs in with original password & TOTP.
    now = datetime.now(timezone.utc)
    auth = LocalAuthService(
        state_dir / "auth.sqlite3",
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    session = auth.login("alice2", password, pyotp.TOTP(totp_secret).at(now), "127.0.0.1")
    assert session.principal_id == "alice2"


@pytest.mark.parametrize("mutation,error", [
    ({"password_hash": "not-argon2"}, "invalid_password_hash"),
    ({"password_hash": "$2b$12$abcdefghijklmnopqrstuv"}, "invalid_password_hash"),
    ({"password_hash": "$argon2id$corrupted"}, "invalid_password_hash"),
    ({"totp_secret_ciphertext": "not-valid-ciphertext"}, "invalid_totp_ciphertext"),
    ({"totp_secret_ciphertext": None, "totp_enabled": True}, "invalid_totp_ciphertext"),
    ({"last_totp_counter": -1}, "invalid_totp_counter"),
    ({"last_totp_counter": True}, "invalid_totp_counter"),
    ({"role": "superuser"}, "invalid_role"),
])
def test_import_owner_login_rejects_invalid_payloads_fail_closed(tmp_path, mutation, error):
    key, _password, password_hash, _secret, ciphertext = _legacy_credentials()
    base = {
        "username": "alice",
        "password_hash": password_hash,
        "totp_secret_ciphertext": ciphertext.decode("ascii"),
        "last_totp_counter": 100,
    }
    base.update(mutation)
    with pytest.raises(LocalAuthError, match=error):
        import_owner_login(tmp_path / "auth.sqlite3", base, encryption_key=key)


def test_import_owner_login_disabled_account_cannot_log_in(tmp_path):
    key, password, password_hash, totp_secret, ciphertext = _legacy_credentials()
    now = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    db_path = tmp_path / "auth.sqlite3"
    import_owner_login(
        db_path,
        {
            "username": "disabled_owner",
            "password_hash": password_hash,
            "totp_secret_ciphertext": ciphertext.decode("ascii"),
            "enabled": False,
        },
        encryption_key=key,
        now=now,
    )
    auth = LocalAuthService(
        db_path,
        encryption_key=key,
        expected_origin="https://radhouse.test",
        clock=lambda: now,
    )
    with pytest.raises(Rejected, match="invalid_credentials"):
        auth.login("disabled_owner", password, pyotp.TOTP(totp_secret).at(now), "127.0.0.1")
