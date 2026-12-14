"""Fixed-file operations in the active Hermes profile, served on the private setup socket."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
from threading import Lock

_LOCK = Lock()
_SOUL = "SOUL.md"
_PREVIOUS = ".radhouse-soul.previous"
_LIMIT = 32_768


def _revision(text):
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def _open_dir(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    if os.fstat(fd).st_uid != os.getuid():
        os.close(fd)
        raise ValueError
    return fd


def _read(directory, name, limit=_LIMIT):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError
        return raw.decode()


def _atomic(directory, name, text):
    tmp = ".profile-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        os.unlink(tmp, dir_fd=directory)
        raise


def _redact(text):
    from agent.redact import REDACTION_UNAVAILABLE, redact_for_egress

    value = redact_for_egress(text)
    if value == REDACTION_UNAVAILABLE:
        raise ValueError
    return value


def _safe(text):
    from approval.threat_patterns import scan_for_threats

    return (text.strip() and len(text.encode()) <= _LIMIT
            and not any(ord(c) < 32 and c not in "\t\n" for c in text)
            and not scan_for_threats(text, scope="strict"))


def _refresh(home, session):
    """Use the same next-turn refresh as hermes sessions refresh-prompts --session."""
    try:
        from persistence_assembly import open_persistence, profile_scope

        with open_persistence(profile_scope(home=home), eager=True) as db:
            if db.sessions.get(session) is None:
                return False
            db.sessions.request_prompt_refresh(db.lineage.tip(session) or session)
            return True
    except Exception:
        # A saved change and adoption in the active session are separate outcomes.
        return False


def _read_notes(directory, target):
    from tools.memory_tool import get_builtin_memory_store_flags
    from hermes_cli.config import load_config

    memory, user = get_builtin_memory_store_flags(load_config())
    if not (user if target == "user" else memory):
        return {"error": "memory_disabled"}
    name = "USER.md" if target == "user" else "MEMORY.md"
    try:
        notes = _open_dir("memories", directory)
    except FileNotFoundError:
        return {"file": name, "text": ""}
    try:
        return {"file": name, "text": _redact(_read(notes, name))}
    finally:
        os.close(notes)


def _change(action, edit, current, previous):
    if action == "undo":
        if not previous or previous["after"] != _revision(current):
            return None
        return previous["before"]
    text = edit["text"]
    if len(text.encode()) > 8192 or _redact(text) != text:
        return None
    if action == "append" and text.strip():
        return current + ("\n" if current.endswith("\n") else "\n\n" if current else "") + text.strip() + "\n"
    if action == "patch":
        old = edit["old_text"]
        if old.strip() and current.count(old) == 1 and _redact(old) == old:
            return current.replace(old, text, 1)
    return None


def _dispatch(directory, home, body):
    edit = body["edit"]
    target, action = edit["target"], edit["action"]
    if target in ("user", "memory") and action == "read":
        return _read_notes(directory, target)
    if target != "soul":
        return {"error": "invalid_target"}
    current = _read(directory, _SOUL)
    revision = _revision(current)
    if action == "read":
        return {"file": _SOUL, "text": _redact(current), "revision": revision}
    if action not in ("append", "patch", "undo") or body.get("permission") != ("undo" if action == "undo" else "edit"):
        return {"error": "owner_request_required"}
    if edit["revision"] != revision:
        return {"error": "profile_changed"}
    try:
        os.stat("distribution.yaml", dir_fd=directory, follow_symlinks=False)
        return {"error": "managed_profile"}
    except FileNotFoundError:
        pass
    previous = json.loads(_read(directory, _PREVIOUS, 4 * _LIMIT) or "{}")
    if previous.get("dispatch") == body["dispatch_key"] and previous.get("after") == revision:
        return {"error": "already_edited_this_turn"}
    updated = _change(action, edit, current, previous)
    if updated is None or updated == current or not _safe(updated):
        return {"error": "profile_edit_rejected"}
    after = _revision(updated)
    backup = json.dumps({"before": current, "after": after, "dispatch": body["dispatch_key"]}, ensure_ascii=False)
    if _read(directory, _SOUL) != current:
        return {"error": "profile_changed"}
    _atomic(directory, _PREVIOUS, backup)
    if _read(directory, _SOUL) != current:
        return {"error": "profile_changed"}
    _atomic(directory, _SOUL, updated)
    os.fsync(directory)
    if _read(directory, _SOUL) != updated:
        return {"error": "save_unverified"}
    return {"file": _SOUL, "state": "saved", "revision": after,
            "refresh_requested": _refresh(home, body["session_id"])}


def handle(body):
    try:
        with _LOCK:
            home = Path(os.environ["HERMES_HOME"])
            if not home.is_absolute() or home.resolve(strict=True) != home:
                raise ValueError
            directory = _open_dir(home)
            try:
                return _dispatch(directory, home, body)
            finally:
                os.close(directory)
    except Exception:
        return {"error": "profile_unavailable"}
