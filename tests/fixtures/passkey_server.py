"""Disposable localhost owner with a browser authenticator for the UI test."""
from pathlib import Path
import socket
import tempfile

from cryptography.fernet import Fernet
import uvicorn

from radhouse.auth.local import LocalAuthService, provision_local_user
from radhouse.chat.admin import AdminService, EffectiveSettings
from radhouse.chat.app import create_app
from tests.test_local_auth import _chat_service


with tempfile.TemporaryDirectory() as folder, socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    origin = "http://localhost:" + str(listener.getsockname()[1])
    root = Path(folder)
    key = Fernet.generate_key().decode()
    db = root / "auth.db"
    provision_local_user(db, encryption_key=key, principal_id="alice", username="alice",
                         password="synthetic browser login", totp_required=False)
    auth = LocalAuthService(db, encryption_key=key, expected_origin=origin, secure_cookie=False)
    service, hermes = _chat_service(root, "alice")
    admin = AdminService(service.store, settings=EffectiveSettings(1800, 43200, 2592000))
    app = create_app(auth, service, admin=admin, connection_socket=str(root / "setup.sock"))
    listener.listen()
    print(origin, flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="error")).run(sockets=[listener])
