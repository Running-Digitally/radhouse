"""First-run setup is isolated from all existing owner, conversation and vault state."""
import json
import os
import secrets

from fastapi.testclient import TestClient
import pyotp
import pytest

from radhouse.chat.main import _load_chat_config, app_factory
from radhouse.chat import onboarding

ORIGIN = "http://127.0.0.1:8090"
HEADERS = {"origin": ORIGIN, "x-radhouse-setup": "1"}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    config = root / "chat.json"
    for name, value in {"CHAT_CONFIG": str(config), "ORIGIN": ORIGIN, "WEB_BIND":"127.0.0.1",
                        "FIRST_RUN":"1", "SETUP_CODE":"", "ALLOW_INTERNAL_HTTP":"1"}.items():
        monkeypatch.setenv("RADHOUSE_"+name, value)
    for service in ("HERMES", "SIDECAR"):
        token = tmp_path / service
        token.write_text(secrets.token_urlsafe(32))
        monkeypatch.setenv("RADHOUSE_"+service+"_TOKEN_FILE",str(token))
    return config


def test_enroll_and_close_setup(fresh):
    with TestClient(app_factory(),base_url=ORIGIN) as web:
        start = "/setup/start"
        data = {"username":"alice"}
        assert web.post(start,json=data).status_code == 403
        assert web.post(start,json=data,headers={**HEADERS,"origin":"https://invalid.example"}).status_code == 403
        assert web.get("/",headers={"x-forwarded-for":"127.0.0.1"}).status_code == 403
        assert web.get("/",headers={"host":"invalid.example"}).status_code == 403
        assert web.get("/connections/status").status_code == 404
        res = web.post(start,json=data,headers=HEADERS)
        assert res.status_code == 200 and res.headers["cache-control"]=="no-store"
        assert res.json()["qr"] and "HttpOnly" in res.headers["set-cookie"]
        totp = pyotp.TOTP(res.json()["secret"])
        finish = "/setup/finish"
        password = secrets.token_urlsafe(24)
        invalid = str((int(totp.now())+1)%1000000).zfill(6)
        bad = web.post(finish,json={"password":password,"code":invalid},headers=HEADERS)
        assert bad.status_code==422 and password not in bad.text and not fresh.exists()
        short = web.post(finish,json={"password":"private","code":totp.now()},headers=HEADERS)
        assert short.status_code==422 and "private" not in short.text
        with TestClient(app_factory(),base_url=ORIGIN) as other:
            assert other.post(finish,json={"password":password,"code":totp.now()},headers=HEADERS).status_code==409
        result = web.post(finish,json={"password":password,"code":totp.now()},headers=HEADERS)
        assert result.json()["next"] == "/settings?welcome=1"
        assert web.get("/auth/session").json()["username"]=="alice"
        assert web.post(start,json=data,headers=HEADERS).status_code==404
        assert fresh.stat().st_mode & 0o777 == 0o600
        assert password not in fresh.read_text() and res.json()["secret"] not in fresh.read_text()
        assert json.loads(fresh.read_text())["owner_id"]=="alice"
    with TestClient(app_factory(),base_url=ORIGIN) as web:
        assert web.get("/setup/options").status_code==404
        assert web.get("/auth/session").status_code==401


@pytest.mark.parametrize("filename", ["auth.sqlite3","chat.sqlite3","chat.sqlite3.files","auth.sqlite3-wal"])
def test_never_claim_an_existing_workspace(fresh,filename):
    fresh.with_name(filename).touch()
    with pytest.raises(ValueError,match="existing_workspace"):
        app_factory()


@pytest.mark.parametrize("auth_published", [False, True])
def test_restart_during_enrollment(fresh, monkeypatch, auth_published):
    with TestClient(app_factory(), base_url=ORIGIN, headers=HEADERS) as web:
        enrollment = web.post("/setup/start", json={"username": "alice"}).json()
        journal = onboarding._pending_config(fresh)
        password = secrets.token_urlsafe(24)
        totp = pyotp.TOTP(enrollment["secret"])
        original_recover = onboarding._recover
        original_write = onboarding._write_private_json

        def fail_before_config(config, fd):
            if journal.exists():
                raise OSError("simulated failure before committing config")
            return original_recover(config, fd)

        def fail_before_auth(path, data):
            original_write(path, data)
            raise OSError("simulated failure before committing auth")

        with monkeypatch.context() as override:
            if auth_published:
                override.setattr(onboarding, "_recover", fail_before_config)
            else:
                override.setattr(onboarding, "_write_private_json", fail_before_auth)
            result = web.post("/setup/finish", json={"password": password, "code": totp.now()})
        assert result.status_code == 503 and journal.exists() and not fresh.exists()

    with TestClient(app_factory(), base_url=ORIGIN, headers=HEADERS) as web:
        assert not journal.exists()
        if auth_published:
            assert fresh.exists()
            assert json.loads(fresh.read_text())["owner_id"] == "alice"
            assert web.post("/setup/start", json={"username": "other"}).status_code == 404
            assert web.get("/auth/session").status_code == 401
        else:
            assert not fresh.exists()
            assert not fresh.with_name("auth.sqlite3").exists()
            assert web.post("/setup/start", json={"username": "alice"}).status_code == 200


def test_service_tokens_follow_compose_rotation(fresh, tmp_path, monkeypatch):
    with TestClient(app_factory(), base_url=ORIGIN, headers=HEADERS) as web:
        enrollment = web.post("/setup/start", json={"username": "alice"}).json()
        response = web.post("/setup/finish", json={
            "password": secrets.token_urlsafe(24),
            "code": pyotp.TOTP(enrollment["secret"]).now(),
        })
        assert response.status_code == 200

    persisted = json.loads(fresh.read_text())
    rotated = {}
    for name in ("hermes", "sidecar"):
        rotated[name] = secrets.token_urlsafe(32)
        (tmp_path / name.upper()).write_text(rotated[name])
    config = _load_chat_config()
    for name, token in rotated.items():
        assert config[f"{name}_bearer"] == token
        assert persisted[f"{name}_bearer"] != token
    with TestClient(app_factory(), base_url=ORIGIN) as web:
        assert web.get("/healthz").status_code == 200
        assert web.get("/setup/options").status_code == 404
    assert json.loads(fresh.read_text()) == persisted

    # A mounted Compose token must never be sent to a manually set endpoint.
    persisted["hermes_endpoint"] = "https://models.example"
    persisted["sidecar_endpoint"] = "https://control.example"
    fresh.write_text(json.dumps(persisted))
    for name in rotated:
        assert _load_chat_config()[f"{name}_bearer"] == persisted[f"{name}_bearer"]
    monkeypatch.delenv("RADHOUSE_HERMES_TOKEN_FILE")
    assert _load_chat_config()["hermes_bearer"] == persisted["hermes_bearer"]


def test_remote_setup_requires_https_and_code(fresh,monkeypatch):
    monkeypatch.setenv("RADHOUSE_WEB_BIND","0.0.0.0")
    with pytest.raises(ValueError,match="first_run"):
        app_factory()
    remote="https://workspace.example"
    monkeypatch.setenv("RADHOUSE_ORIGIN",remote)
    with pytest.raises(ValueError,match="first_run"):
        app_factory()
    value = secrets.token_urlsafe(32)
    monkeypatch.setenv("RADHOUSE_SETUP_CODE",value)
    with TestClient(app_factory(),base_url=remote,headers={**HEADERS,"origin":remote}) as web:
        assert web.get("/setup/options").json()=={"requires_code":True}
        assert web.post("/setup/start",json={"username":"owner"}).status_code==403
        res=web.post("/setup/start",json={"username":"owner","setup_code":value})
        assert "Secure" in res.headers["set-cookie"] and value not in res.text
