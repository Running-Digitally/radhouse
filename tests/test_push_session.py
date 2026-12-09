"""Notification session checks read live SQLite authority without extending expiry."""
import hashlib
import sqlite3

import pytest

from tests.test_local_reauthentication import local_client  # noqa: F401


def test_notification_check_does_not_extend_session(local_client, clock):
    _, auth, totp, password = local_client
    session = auth.login("alice", password, totp.at(clock()), "synthetic-source")
    digest = hashlib.sha256(session.token.encode()).hexdigest()
    with sqlite3.connect(auth.db_path) as db:
        db.row_factory = sqlite3.Row
        before = dict(db.execute("SELECT * FROM sessions WHERE token_hash = ?", (digest,)).fetchone())
    clock.advance(minutes=10)
    assert auth.notification_session_active(
        digest, session.principal_id, session.conversation_id, session.binding_revision
    )
    with sqlite3.connect(auth.db_path) as db:
        db.row_factory = sqlite3.Row
        after = dict(db.execute("SELECT * FROM sessions WHERE token_hash = ?", (digest,)).fetchone())
    assert before == after
    clock.advance(minutes=21)
    assert not auth.notification_session_active(
        digest, session.principal_id, session.conversation_id, session.binding_revision
    )


@pytest.mark.parametrize("change", ["revoked", "inactive", "binding", "foreign", "malformed"])
def test_notification_check_rejects_stale_authority(local_client, clock, change):
    _, auth, totp, password = local_client
    session = auth.login("alice", password, totp.at(clock()), "synthetic-source")
    digest = hashlib.sha256(session.token.encode()).hexdigest()
    owner = session.principal_id
    with sqlite3.connect(auth.db_path) as db:
        if change == "revoked":
            db.execute("UPDATE sessions SET revoked_at = ? WHERE token_hash = ?", (clock().timestamp(), digest))
        elif change == "inactive":
            db.execute("UPDATE accounts SET active = 0 WHERE principal_id = ?", (owner,))
        elif change == "binding":
            db.execute("UPDATE accounts SET binding_revision = binding_revision + 1 WHERE principal_id = ?", (owner,))
    if change == "foreign":
        owner = "foreign-owner"
    if change == "malformed":
        digest = "raw-session-value"
    assert not auth.notification_session_active(
        digest, owner, session.conversation_id, session.binding_revision
    )
