"""Exercise skill and WebAuthn boundaries with real local sessions."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.hashes import SHA256
from fastapi.testclient import TestClient
from fido2.cose import ES256
from fido2.utils import websafe_encode
from fido2.webauthn import AttestedCredentialData, AttestationObject, AuthenticatorData
import pytest

from radhouse.auth.local import LocalAuthService, provision_local_user
from radhouse.chat.app import create_app
from radhouse.chat import connections
from tests.test_local_auth import _chat_service
from tests.test_chat_skills import SKILL

ORIGIN = "https://workspace.example.test"
SECURITY = "/auth/skill-security"
KEYS = "/auth/passkeys/"
LOGIN = {"username": "alice", "password": "example synthetic password"}


@pytest.fixture
def owner(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode()
    path = tmp_path / "auth.db"
    now = [datetime.now(timezone.utc)]
    def rotate():
        provision_local_user(path, encryption_key=key, principal_id="alice", **LOGIN, totp_required=False)
    rotate()
    auth = LocalAuthService(path, encryption_key=key, expected_origin=ORIGIN,
                            additional_origins=["https://alias.example.test"], clock=lambda: now[0])
    service, hermes = _chat_service(tmp_path, "alice")
    monkeypatch.setenv("RADHOUSE_PLUGIN_MANAGEMENT", "1")
    monkeypatch.setattr(connections, "exchange", lambda *a, **kw: {"state":"installed","name":SKILL["name"]})
    app = create_app(auth, service, admin=object(), connection_socket="fixture")
    with TestClient(app, base_url=ORIGIN) as web:
        web.headers["origin"] = ORIGIN
        login = web.post("/auth/login", json=LOGIN).json()
        assert login["features"]["skill_security"]
        web.headers["x-radhouse-csrf"] = login["csrf_token"]
        yield web, now, rotate, path
    hermes.client.close()


def test_active_review_and_stricter_account_preference(owner):
    web, now, _, _ = owner
    post = lambda path, data={}: web.post(path, json=data)
    save = lambda: post("/connections/skills", SKILL)
    assert web.post(SECURITY, headers={"x-radhouse-csrf":"wrong"}, json={"verify":True}).status_code == 403
    assert post(SECURITY).json() == {"verify":False}
    now[0] += timedelta(minutes=11)
    assert save().status_code == 200
    assert post(SECURITY, {"verify":True}).status_code == 403
    assert post("/auth/reauthenticate", {"password":LOGIN["password"]}).status_code == 200
    assert post(SECURITY, {"verify":True}).json()["verify"]
    key = ed25519.Ed25519PrivateKey.generate()
    encode = lambda data: base64.b64encode(data).decode()
    assert post(SECURITY+"/device", {"public_key":encode(key.public_key().public_bytes_raw())}).json()["enabled"]
    now[0] += timedelta(minutes=11)
    assert save().json()["error"] == "reauthentication_required"
    challenge = lambda: post(SECURITY+"/challenge").json()["challenge"]
    verify = lambda data: post(SECURITY+"/verify", {"signature":encode(key.sign(data.encode()))})
    msg = "radhouse-skill-v1\n"+ORIGIN+"\n"+challenge()
    assert not verify(msg+"x").json()["verified"]
    assert verify(msg).status_code == 409
    msg = "radhouse-skill-v1\n"+ORIGIN+"\n"+challenge()
    assert verify(msg).json()["verified"]
    assert verify(msg).status_code == 409
    assert save().status_code == 200
    assert post(SECURITY, {"verify":False}).status_code == 403
    assert post(KEYS+"register/options").status_code == 403
    assert post("/auth/logout").status_code == 204
    assert save().status_code == 401
    other = post("/auth/login", LOGIN).json()
    web.headers["x-radhouse-csrf"] = other["csrf_token"]
    assert post(SECURITY).json()["verify"]
    assert post(SECURITY+"/challenge").status_code == 409


def test_webauthn_proofs_session_binding_and_rotation(owner):
    web, now, rotate, path = owner
    post = lambda route, body={}: web.post(KEYS+route, json=body)
    assert web.post(KEYS+"login/options",headers={"origin":"https://foreign.example.test"}).status_code == 403
    assert web.post(KEYS+"register/options",headers={"x-radhouse-csrf":""}).status_code == 403
    options = post("register/options").json()
    assert options["authenticatorSelection"]["userVerification"] == "required"
    key = ec.generate_private_key(ec.SECP256R1())
    raw = b"example-credential"
    credential = AttestedCredentialData.create(bytes(16), raw, ES256.from_cryptography_key(key.public_key()))
    rp = hashlib.sha256(options["rp"]["id"].encode()).digest()
    def client(kind, challenge, origin=ORIGIN):
        return json.dumps({"type":"webauthn."+kind,"origin":origin,"challenge":challenge}).encode()
    def payload(data, **fields):
        return {"credential":{"type":"public-key","id":websafe_encode(raw),"rawId":websafe_encode(raw),
                              "response":{"clientDataJSON":websafe_encode(data),**fields}}}
    registration = AttestationObject.create("none", AuthenticatorData.create(rp, 69, 0, credential), {})
    body = payload(client("create",options["challenge"]),attestationObject=websafe_encode(registration))
    assert post("register",body).json() == {"registered":True}
    assert post("register",body).status_code == 403
    assert len(post("list").json()["keys"]) == 1
    def assertion(mode="login", origin=ORIGIN, flags=5, counter=1, handle=None):
        opts = post(mode+"/options").json()
        assert opts["userVerification"] == "required" and not opts.get("allowCredentials")
        data = client("get",opts["challenge"],origin)
        proof = AuthenticatorData.create(rp, flags, counter)
        signature = key.sign(proof+hashlib.sha256(data).digest(),ec.ECDSA(SHA256()))
        return payload(data,authenticatorData=websafe_encode(proof),signature=websafe_encode(signature),
                       userHandle=handle or options["user"]["id"])
    now[0] += timedelta(minutes=11)
    assert post("confirm",assertion("confirm")).json()["verified"]
    assert post("register/options").status_code == 200
    assert web.post("/auth/logout").status_code == 204
    for invalid in ({"flags":1},{"origin":"https://alias.example.test"},{"handle":"Zm9v"}):
        assert post("login",assertion(**invalid)).status_code == 403
    old = assertion(counter=2)
    now[0] += timedelta(seconds=121)
    assert post("login",old).status_code == 403
    valid = assertion(counter=2)
    result = post("login",valid)
    assert result.json()["username"] == "alice" and "HttpOnly" in result.headers["set-cookie"]
    assert post("login",valid).status_code == 403
    assert post("login",assertion(counter=2)).status_code == 403
    rotate()
    assert post("login",assertion(counter=3)).status_code == 403
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT 1 FROM passkeys").fetchone()
