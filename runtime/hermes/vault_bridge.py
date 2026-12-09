"""Local login operations for the already-owned Radhouse browser.

The runtime owns authentication, profile scope and the controller reservation.
It passes an internal browser access object, never one decoded from HTTP. All
inspection and filling stay inside that reservation on the same native channel.
There is no CLI, external-manager discovery or model-facing secret resolver.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from pathlib import Path
import json
import os
import re
import secrets
import stat
from typing import Protocol
from urllib.parse import urlsplit


LOGIN_TOOLS = ("browser_login_list", "browser_login_fill")
LOGIN_TOOL_DEFINITIONS = (
    {
        "name": "browser_login_list",
        "description": "List saved local login handles and metadata. Passwords are never returned.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "browser_login_fill",
        "description": (
            "Fill the current page's password field from a saved local login handle. "
            "The exact saved origin must match; this does not submit the form. "
            "Complete verification codes through human browser control."
        ),
        "parameters": {
            "type": "object", "properties": {"handle": {"type": "string"}},
            "required": ["handle"], "additionalProperties": False,
        },
    },
)


class VaultRejected(ValueError):
    """A fixed code, never caller input, decrypted values or native diagnostics."""


class BrowserAccess(Protocol):
    """Trusted, controller-reserved access to one existing native generation.

    Evaluation returns only the matched ACK's result. Transport uncertainty
    propagates to the runtime, which retains its command and recovery state.
    Secret-bearing expressions must never enter argv, logs or retained payloads.
    """

    def current_origin(self) -> str: ...

    def evaluate(self, expression: str, *, secret: bool = False): ...


def _text(value, *, empty=False):
    if type(value) is not str or "\x00" in value or not empty and not value:
        raise VaultRejected("login_arguments_invalid")
    return value


def _handle(value):
    if type(value) is not str or re.fullmatch(r"vault_[a-f0-9]{12}", value) is None:
        raise VaultRejected("login_handle_invalid")
    return value


def _normalize_origin_fallback(value: str) -> str:
    parts = urlsplit(value)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parts.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    return f"{scheme}://{host}" + (f":{port}" if port is not None else "")


def _register_redaction_secret(secret: str) -> None:
    registered_native = False
    try:
        from agent.redact import register_vault_redaction_value
        register_vault_redaction_value(secret)
        registered_native = True
    except ImportError:
        pass
    try:
        import sys
        bridge = sys.modules.get("radhouse_hermes_bridge")
        if bridge is not None and hasattr(bridge, "register_vault_redaction_value"):
            bridge.register_vault_redaction_value(secret, sync_native=not registered_native)
    except Exception:
        pass


def _origin(access):
    # Transport exceptions must reach the runtime so an uncertain native ACK
    # cannot accidentally release its control reservation.
    value = access.current_origin()
    try:
        parts = urlsplit(value)
        if (type(value) is not str or parts.scheme not in {"http", "https"}
                or not parts.hostname or parts.username or parts.password
                or any(ord(c) < 32 for c in value)
                or parts.port is not None and not 1 <= parts.port <= 65535):
            raise ValueError
        try:
            from agent.vault_store import normalize_origin
        except ImportError:
            normalize_origin = _normalize_origin_fallback
        return normalize_origin(value)
    except Exception:
        raise VaultRejected("login_origin_unavailable") from None


def _decoded(value):
    try:
        for _ in range(2):
            if type(value) is not str:
                break
            value = json.loads(value)
        return value
    except (ValueError, TypeError):
        raise VaultRejected("login_page_unavailable") from None


def _metadata(item):
    return {"id": item.id, "kind": "login", "label": item.label,
            "origin": item.origin, "created_at": item.created_at,
            "identifier_type": item.identifier_type, "identifier": item.identifier}


class VaultBridge:
    def __init__(self, profile_home: str | Path):
        self.profile_home = Path(profile_home).absolute()
        self.base = self.profile_home / "vault"

    def _private_paths(self):
        try:
            for path in (self.profile_home, self.base):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    if path == self.base:
                        continue
                    raise
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o077):
                    raise ValueError
            for name in ("vault.key", "vault.json.enc"):
                try:
                    info = (self.base / name).lstat()
                except FileNotFoundError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    raise ValueError
        except Exception:
            raise VaultRejected("login_store_unavailable") from None

    def _store(self):
        try:
            from hermes_constants import get_hermes_home
            from agent.vault_store import VaultStore
        except ImportError:
            self._private_paths()
            return _StandaloneVaultStore(self.base)
        try:
            if Path(get_hermes_home()).absolute() != self.profile_home:
                raise ValueError
        except Exception:
            raise VaultRejected("login_profile_unavailable") from None
        self._private_paths()
        try:
            return VaultStore(self.base)
        except Exception:
            raise VaultRejected("login_store_unavailable") from None

    def _store_call(self, store, method, *args, **kwargs):
        try:
            result = getattr(store, method)(*args, **kwargs)
        except Exception:
            raise VaultRejected("login_store_unavailable") from None
        self._private_paths()
        return result

    def save_login(self, access: BrowserAccess, *, label, identifier_type, identifier, password):
        label, identifier = _text(label).strip(), _text(identifier).strip()
        password = _text(password)
        if (not label or not identifier or type(identifier_type) is not str
                or identifier_type not in {"email", "phone", "username"}):
            raise VaultRejected("login_arguments_invalid")
        origin = _origin(access)
        store = self._store()
        _register_redaction_secret(password)
        item = self._store_call(store, "add_item", "login", label,
                                {"identifier_type": identifier_type, "identifier": identifier,
                                 "password": password}, origin=origin)
        return {"success": True, "item": _metadata(item)}

    def list_logins(self, access: BrowserAccess):
        # The runtime has already reserved the owner's browser/profile. Reading
        # metadata does not depend on a web origin, including on about:blank.
        store = self._store()
        items = self._store_call(store, "list_items")
        return {"success": True, "items": [_metadata(item) for item in items
                                            if item.kind == "login" and _valid_local_id(item.id)]}

    def remove_login(self, access: BrowserAccess, *, handle):
        _handle(handle)
        store = self._store()
        item = self._store_call(store, "get_meta", handle)
        if item is None or item.kind != "login":
            raise VaultRejected("login_not_found")
        return {"success": True, "removed": self._store_call(store, "remove_item", handle)}

    def fill_login(self, access: BrowserAccess, *, handle):
        _handle(handle)
        origin = _origin(access)
        store = self._store()
        item = self._store_call(store, "get_meta", handle)
        if item is None or item.kind != "login":
            raise VaultRejected("login_not_found")
        if item.origin != origin:
            raise VaultRejected("login_origin_mismatch")
        try:
            from agent.vault_login_classifier import (
                LoginControl as _ControlCls,
                build_fill_js as _build_fill,
                build_inspection_js as _build_inspect,
                classify_login_control as _classify,
                select_password_fill as _select_fill,
            )
        except ImportError:
            _ControlCls = LoginControl
            _build_inspect = build_inspection_js
            _classify = classify_login_control
            _select_fill = select_password_fill
            _build_fill = build_fill_js
        nonce = secrets.token_hex(8)
        raw = _decoded(access.evaluate(_build_inspect(nonce), secret=False))
        if type(raw) is not list:
            raise VaultRejected("login_page_unavailable")
        try:
            classified = [control for entry in raw if type(entry) is dict
                          if (control := _classify(_ControlCls.from_dict(entry))) is not None]
        except Exception:
            raise VaultRejected("login_page_unavailable") from None
        if not _select_fill(classified, "inspection-only"):
            raise VaultRejected("login_field_unavailable")
        secret = self._store_call(store, "resolve_secret", handle)
        password = secret.get("password") if type(secret) is dict else None
        if type(password) is not str or not password:
            raise VaultRejected("login_store_unavailable")
        fills = _select_fill(classified, password)
        if not fills:
            raise VaultRejected("login_field_unavailable")
        _register_redaction_secret(password)
        # Native script reasserts the exact origin synchronously before writing.
        # Only the trusted reserved channel receives this secret-bearing string.
        result = _decoded(access.evaluate(_build_fill(fills, expected_origin=origin, nonce=nonce), secret=True))
        if type(result) is not dict:
            raise VaultRejected("login_page_unavailable")
        if result.get("refused") == "origin_changed":
            raise VaultRejected("login_origin_changed")
        filled = result.get("filled")
        if type(filled) is not int or filled not in (0, 1):
            raise VaultRejected("login_page_unavailable")
        return {"success": bool(filled), "filled_fields": filled, "kind": "login", "origin": origin}


_NON_LOGIN_PASSWORD_RE = re.compile(
    r"(?:^|[\s._-])(?:confirm|repeat|retype|verify|verification|otp|totp|mfa|2fa|"
    r"one[-_ ]?time|passcode|pin|new[-_ ]?password|newpassword|cvv|cvc|security[-_ ]?code)(?:$|[\s._-])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LoginControl:
    """Self-contained DOM metadata for one inspected input control (never holds values)."""

    index: int
    tag: str
    input_type: str
    autocomplete: str = ""
    name: str = ""
    element_id: str = ""
    placeholder: str = ""
    aria_label: str = ""
    visible: bool = False
    disabled: bool = False
    readonly: bool = False
    token: str = ""

    @classmethod
    def from_dict(cls, entry: dict) -> "LoginControl":
        if type(entry) is not dict:
            raise ValueError("invalid_login_control")
        index = entry.get("index")
        if type(index) is not int or index < 0:
            raise ValueError("invalid_login_control")
        tag = str(entry.get("tag") or "input").strip().lower()
        input_type = str(entry.get("input_type", entry.get("type", "")) or "").strip().lower()
        return cls(
            index=index,
            tag=tag,
            input_type=input_type,
            autocomplete=str(entry.get("autocomplete") or "").strip().lower(),
            name=str(entry.get("name") or "").strip().lower(),
            element_id=str(entry.get("id", entry.get("element_id", "")) or "").strip().lower(),
            placeholder=str(entry.get("placeholder") or "").strip().lower(),
            aria_label=str(entry.get("aria_label") or "").strip().lower(),
            visible=bool(entry.get("visible", False)),
            disabled=bool(entry.get("disabled", False)),
            readonly=bool(entry.get("readonly", False)),
        )


def classify_login_control(control: LoginControl) -> LoginControl | None:
    """Classify a visible, writable top-level password input; reject OTP/new/confirm fields."""
    if not isinstance(control, LoginControl):
        return None
    if (
        control.tag != "input"
        or control.input_type != "password"
        or not control.visible
        or control.disabled
        or control.readonly
    ):
        return None
    ac_tokens = set(control.autocomplete.split())
    if "one-time-code" in ac_tokens or "new-password" in ac_tokens:
        return None
    hints = " ".join(
        part for part in (control.name, control.element_id, control.placeholder, control.aria_label) if part
    )
    if hints and _NON_LOGIN_PASSWORD_RE.search(hints):
        return None
    token = "current-password" if "current-password" in ac_tokens else "password"
    return LoginControl(
        index=control.index,
        tag=control.tag,
        input_type=control.input_type,
        autocomplete=control.autocomplete,
        name=control.name,
        element_id=control.element_id,
        placeholder=control.placeholder,
        aria_label=control.aria_label,
        visible=control.visible,
        disabled=control.disabled,
        readonly=control.readonly,
        token=token,
    )


def select_password_fill(classified: list[LoginControl], password: str) -> list[dict]:
    """Select one unambiguous password target; fail closed if none or multiple candidates exist."""
    if not classified or type(password) is not str or not password:
        return []
    explicit = [item for item in classified if item.token == "current-password"]
    if len(explicit) == 1:
        chosen = explicit[0]
    elif len(explicit) > 1:
        return []
    else:
        generic = [item for item in classified if item.token == "password"]
        if len(generic) != 1:
            return []
        chosen = generic[0]
    return [{"index": chosen.index, "token": chosen.token, "value": password}]


def build_inspection_js(nonce: str) -> str:
    """Build DOM inspection JS that tags top-level inputs without reading any field values."""
    if type(nonce) is not str or not re.fullmatch(r"[A-Fa-f0-9]{16,64}", nonce):
        raise ValueError("invalid_inspection_nonce")
    nonce_json = json.dumps(nonce)
    return (
        "(() => {"
        f" const nonce = {nonce_json};"
        " const inputs = Array.from(document.querySelectorAll('input'));"
        " const items = [];"
        " inputs.forEach((el, idx) => {"
        "   el.dataset.radhouseVaultNonce = nonce;"
        "   el.dataset.radhouseVaultIdx = String(idx);"
        "   const style = window.getComputedStyle(el);"
        "   const rect = el.getBoundingClientRect();"
        "   const visible = !el.hidden && style.display !== 'none' && style.visibility !== 'hidden'"
        "     && parseFloat(style.opacity || '1') > 0 && rect.width > 0 && rect.height > 0;"
        "   items.push({"
        "     index: idx,"
        "     tag: (el.tagName || '').toLowerCase(),"
        "     type: (el.getAttribute('type') || el.type || 'text').toLowerCase(),"
        "     autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),"
        "     name: (el.getAttribute('name') || '').slice(0, 128),"
        "     id: (el.id || '').slice(0, 128),"
        "     placeholder: (el.getAttribute('placeholder') || '').slice(0, 128),"
        "     aria_label: (el.getAttribute('aria-label') || '').slice(0, 128),"
        "     visible: Boolean(visible),"
        "     disabled: Boolean(el.disabled),"
        "     readonly: Boolean(el.readOnly)"
        "   });"
        " });"
        " return JSON.stringify(items);"
        "})()"
    )


def build_fill_js(fills: list[dict], *, expected_origin: str, nonce: str) -> str:
    """Build origin-checked password fill JS that never submits the form or echoes secrets."""
    if type(nonce) is not str or not re.fullmatch(r"[A-Fa-f0-9]{16,64}", nonce):
        raise ValueError("invalid_fill_nonce")
    if type(expected_origin) is not str or not expected_origin:
        raise ValueError("invalid_expected_origin")
    payload = [{"index": int(item["index"]), "value": str(item["value"])} for item in fills]
    return (
        "(() => {"
        f" const expectedOrigin = {json.dumps(expected_origin)};"
        f" const nonce = {json.dumps(nonce)};"
        f" const fills = {json.dumps(payload, ensure_ascii=False)};"
        " let currentOrigin = '';"
        " try {"
        "   const u = new URL(window.location.href);"
        "   const proto = (u.protocol || '').toLowerCase();"
        "   const host = (u.hostname || '').toLowerCase();"
        "   const port = u.port && !((proto === 'http:' && u.port === '80') || (proto === 'https:' && u.port === '443')) ? ':' + u.port : '';"
        "   currentOrigin = proto + '//' + host + port;"
        " } catch (_e) {"
        "   return JSON.stringify({refused: 'origin_changed', filled: 0});"
        " }"
        " if (currentOrigin !== expectedOrigin) {"
        "   return JSON.stringify({refused: 'origin_changed', filled: 0});"
        " }"
        " const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;"
        " let filled = 0;"
        " const inputs = Array.from(document.querySelectorAll('input'));"
        " for (const item of fills) {"
        "   const el = inputs.find((node) => node.dataset.radhouseVaultNonce === nonce && node.dataset.radhouseVaultIdx === String(item.index));"
        "   if (!el || !el.isConnected || el.tagName !== 'INPUT' || (el.type || '').toLowerCase() !== 'password' || el.disabled || el.readOnly) {"
        "     continue;"
        "   }"
        "   if (setter) { setter.call(el, item.value); } else { el.value = item.value; }"
        "   el.dispatchEvent(new Event('input', {bubbles: true}));"
        "   el.dispatchEvent(new Event('change', {bubbles: true}));"
        "   delete el.dataset.radhouseVaultNonce;"
        "   delete el.dataset.radhouseVaultIdx;"
        "   filled += 1;"
        " }"
        " return JSON.stringify({filled});"
        "})()"
    )


def _valid_local_id(value):
    return type(value) is str and re.fullmatch(r"vault_[a-f0-9]{12}", value) is not None


class _StandaloneVaultItem:
    def __init__(self, data):
        self.id = data["id"]
        self.kind = data["kind"]
        self.label = data["label"]
        self.origin = data["origin"]
        self.created_at = data["created_at"]
        self.identifier_type = data["identifier_type"]
        self.identifier = data["identifier"]


def _fsync_directory(path: Path) -> None:
    try:
        dir_fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


class _StandaloneVaultStore:
    """Private 0600 Fernet-encrypted local login store when running standalone in radhouse-sidecard."""

    def __init__(self, base: Path):
        self.base = Path(base)

    def _ensure_private_base(self) -> None:
        self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.base.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
            raise PermissionError("vault_base_permissions_invalid")

    @contextmanager
    def _locked(self):
        self._ensure_private_base()
        lock_path = self.base / ".vault.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
                raise PermissionError("vault_lock_permissions_invalid")
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _read_private_file(self, path: Path) -> bytes:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise PermissionError("vault_file_permissions_invalid")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                return stream.read()
        finally:
            if fd >= 0:
                os.close(fd)

    def _atomic_write(self, target: Path, data: bytes) -> None:
        tmp = self.base / f".{target.name}.{secrets.token_hex(6)}.tmp"
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
            _fsync_directory(self.base)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def _fernet_locked(self):
        from cryptography.fernet import Fernet
        key_path = self.base / "vault.key"
        try:
            key_bytes = self._read_private_file(key_path).strip()
        except FileNotFoundError:
            key_bytes = Fernet.generate_key()
            self._atomic_write(key_path, key_bytes)
        return Fernet(key_bytes)

    def _load_locked(self):
        enc = self.base / "vault.json.enc"
        try:
            ciphertext = self._read_private_file(enc)
        except FileNotFoundError:
            return {"items": {}}
        return json.loads(self._fernet_locked().decrypt(ciphertext).decode("utf-8"))

    def _save_locked(self, payload):
        token = self._fernet_locked().encrypt(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        self._atomic_write(self.base / "vault.json.enc", token)

    def add_item(self, kind, label, secret, *, origin):
        from datetime import datetime, timezone
        with self._locked():
            data = self._load_locked()
            handle = "vault_" + secrets.token_hex(6)
            meta = {
                "id": handle,
                "kind": kind,
                "label": label,
                "origin": origin,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "identifier_type": secret["identifier_type"],
                "identifier": secret["identifier"],
            }
            data["items"][handle] = {"meta": meta, "secret": dict(secret)}
            self._save_locked(data)
            return _StandaloneVaultItem(meta)

    def list_items(self):
        with self._locked():
            data = self._load_locked()
            return [_StandaloneVaultItem(entry["meta"]) for entry in data.get("items", {}).values()]

    def get_meta(self, handle):
        with self._locked():
            entry = self._load_locked().get("items", {}).get(handle)
            return _StandaloneVaultItem(entry["meta"]) if entry else None

    def resolve_secret(self, handle):
        with self._locked():
            entry = self._load_locked().get("items", {}).get(handle)
            return dict(entry["secret"]) if entry else None

    def remove_item(self, handle):
        with self._locked():
            data = self._load_locked()
            existed = handle in data.get("items", {})
            if existed:
                del data["items"][handle]
                self._save_locked(data)
            return existed
