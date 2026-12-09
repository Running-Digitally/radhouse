"""Standing responsibility authority checks durable account binding without extending sessions."""
import sqlite3

from radhouse.chat.commitment_routes import standing_authorizer
from tests.test_local_reauthentication import local_client, login  # noqa: F401


def test_standing_grant_reads_binding_without_extending_sessions(local_client, clock):
    client, auth, totp, password = local_client
    assert login(client, password, totp.at(clock())).status_code == 200
    with sqlite3.connect(auth.db_path) as db:
        db.row_factory = sqlite3.Row
        binding = dict(db.execute(
            "SELECT conversation_id, binding_revision FROM accounts WHERE principal_id = 'alice'"
        ).fetchone())
        before = dict(db.execute(
            "SELECT * FROM sessions WHERE principal_id = 'alice'"
        ).fetchone())
    authorize = standing_authorizer(auth)
    clock.advance(minutes=30)
    args = ("alice", binding["conversation_id"], binding["binding_revision"])
    assert authorize(*args) is True
    with sqlite3.connect(auth.db_path) as db:
        db.row_factory = sqlite3.Row
        after = dict(db.execute(
            "SELECT * FROM sessions WHERE principal_id = 'alice'"
        ).fetchone())
        assert after == before
        db.execute("UPDATE sessions SET revoked_at = ? WHERE principal_id = 'alice'", (clock().timestamp(),))
    # The explicit standing grant survives sign-out; delivery still needs a
    # separately valid device session. Account/binding revocation stops review.
    assert authorize(*args) is True
    with sqlite3.connect(auth.db_path) as db:
        db.execute("UPDATE accounts SET binding_revision = binding_revision + 1 WHERE principal_id = 'alice'")
    assert authorize(*args) is False
    with sqlite3.connect(auth.db_path) as db:
        db.execute("UPDATE accounts SET active = 0 WHERE principal_id = 'alice'")
    assert authorize("alice", binding["conversation_id"], binding["binding_revision"] + 1) is False
