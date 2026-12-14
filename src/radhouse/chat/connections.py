"""Owner-only setup API. The app has no access to the Docker API or Hermes files."""
import hashlib
import json
import os
import re
from pathlib import Path
import socket
import stat
import tempfile
import threading
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .types import Rejected


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: Literal["chatgpt", "openai", "gemini", "anthropic", "openrouter", "google-ultra", "nous", "grok", "copilot"]
    model: str = Field(default="", max_length=128, pattern=r"^[a-zA-Z0-9_./:+-]*$")
    key: SecretStr | None = None


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern="^[a-f0-9]{32}$")


class Callback(Ticket):
    url: SecretStr = Field(max_length=4096)


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["install", "enable", "disable", "apply"]
    name: str = Field(default="", pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    sha: str = Field(default="", pattern="^[a-f0-9]{40}$")
    reviewed: Literal[True]
    provider_consent: bool = False


class Result(BaseModel):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    state: Literal["reloading", "starting", "waiting", "saved", "failed", "expired", "cancelled"]
    code: str | None = Field(default=None, pattern="^[A-Za-z0-9-]{4,24}$")
    url: str | None = Field(default=None, max_length=4096,
        pattern=r"^https://(accounts\.google\.com|portal\.nousresearch\.com|accounts\.x\.ai|auth\.x\.ai|github\.com)/[!-~]+$")
    callback: bool = False


class DefaultModel(BaseModel):
    provider: str | None
    model: str | None


class LocalQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    address: str = Field(min_length=1, max_length=128)
    key: SecretStr | None = Field(default=None, max_length=2048)
    saved: str = Field(default="", pattern=r"^(?:custom:rh-local-[a-f0-9]{16})?$")


class LocalChoice(LocalQuery):
    model: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_./:-]+$")


class LocalServer(BaseModel):
    provider: str = Field(pattern="^custom:rh-local-[a-f0-9]{16}$")
    address: str = Field(max_length=128)
    model: str = Field(max_length=128)
    requires_key: bool


class LocalModels(BaseModel):
    address: str = Field(max_length=128)
    models: list[str] = Field(min_length=1, max_length=512)


class Status(BaseModel):
    local_servers: list[LocalServer] = Field(default_factory=list, max_length=32)
    default: DefaultModel
    models: dict[str, str]
    total: int
    copilot_status: Literal["available","installed","enabled","blocked"] | None = None
    needs_reload: bool = False
    operation: Literal["connect","install","enable","disable","apply"] | None = None
    target: str | None = Field(default=None, max_length=64)
    pending_device: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")


class Plugin(BaseModel):
    status: Literal["available", "installed", "enabled", "blocked"] = "available"
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    sha: str = Field(pattern="^[a-f0-9]{40}$")
    description: str
    repo: str = Field(pattern=r"^https://(github|gitlab)\.com/[a-zA-Z0-9._/-]+$")
    category: str | None
    tier: str
    version: str | None
    tools: list[str]
    hooks: list[str]
    middleware: list[str]
    requires_env: list[str]


class Catalog(BaseModel):
    total: int
    items: list[Plugin] = Field(max_length=8)


def exchange(path, payload, *, timeout=5):
    info = Path(path).lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError("private_socket_required")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        sock.sendall(json.dumps(payload, ensure_ascii=False).encode() + b"\n")
        with sock.makefile("rb") as reader:
            raw = reader.readline(256 * 1024)
            if not raw.endswith(b"\n"):
                raise ValueError("invalid_setup_response")
            return json.loads(raw)


GRANT_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}@[0-9a-f]{40}:[A-Za-z][A-Za-z0-9_-]{0,127}$"


class Permission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    grant: str = Field(pattern=GRANT_PATTERN)
    allow: bool


def manage():
    return os.getenv("RADHOUSE_PLUGIN_MANAGEMENT", "1") == "1"


def managed_tools():
    return manage() and not os.environ.get("RADHOUSE_PLUGIN_GRANTS", "").strip()


def _approved(file):
    fixed = os.environ.get("RADHOUSE_PLUGIN_GRANTS", "").strip()
    if fixed:
        return [s.strip() for s in fixed.split(",")]
    if not manage() or not file:
        return []
    try:
        info = file.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 4096):
            return []
        return file.read_text().splitlines()
    except OSError:
        return []


def _write_grants(file, wanted):
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=".plugin-tools-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write("\n".join(wanted))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, file)
    finally:
        Path(tmp).unlink(missing_ok=True)


def grants(path, file=None, *, requested=None):
    """Intersect web owner consent with a fresh check of the actual installed tools."""
    wanted = _approved(file) if requested is None else requested
    if not wanted or not path or len(wanted) > 8 or len(set(wanted)) != len(wanted):
        return []
    if any(not re.fullmatch(GRANT_PATTERN, s) for s in wanted):
        return []
    try:
        advertised = exchange(path, {"op": "grants", "requested": ",".join(wanted)}).get("grants")
    except (AttributeError, OSError, ValueError, RecursionError):
        return []
    return wanted if isinstance(advertised, list) and set(wanted) <= set(advertised) else []


class SkillInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    description: str = Field(min_length=1, max_length=60)


class Skill(SkillInfo):
    instructions: str = Field(min_length=1, max_length=24_576)


class SkillList(BaseModel):
    skills: list[SkillInfo]


class SkillReceipt(BaseModel):
    name: str
    state: Literal["installed"]


def create_router(path, authorize, file, security=None):
    changing = threading.Lock()
    router = APIRouter(prefix="/connections")

    def recent(request):
        before = authorize(request)
        if not before.assurance_until or before.assurance_until <= datetime.now(timezone.utc):
            raise Rejected("reauthentication_required", 403)
        return before

    def call(request, op, response_type, **fields):
        protected = {"connect", "plugin", "callback", "local", "local_models"}
        before = recent(request) if op in protected else authorize(request)
        if op == "skill_create" and security:
            security.preference(before, enforce=True)
        binding = hashlib.sha256(before.token.encode()).hexdigest()
        try:
            payload = exchange(path, {"op": op, "binding": binding, **fields})
            if not isinstance(payload, dict):
                raise ValueError
            error = payload.get("error")
            if error in ("invalid_skill", "skill_location_managed", "skill_blocked", "skill_pending",
                         "skill_conflict", "skill_unverified"):
                raise Rejected(error, 409)
            if error in ("local_address", "local_response", "local_unreachable", "local_auth",
                         "local_empty", "local_changed", "local_limit"):
                raise Rejected(error, 422)
            if error in ("invalid_request", "setup_in_progress", "setup_not_found", "plugin_conflict",
                         "check_provider_config", "plugin_is_default_provider"):
                raise Rejected(error, 422 if error == "invalid_request" else 409)
            data = response_type.model_validate(payload, strict=True).model_dump(exclude_unset=True)
        except (OSError, ValueError, RecursionError):
            raise Rejected("connections_unavailable", 503) from None
        after = authorize(request)
        if (before.token, before.binding_revision) != (after.token, after.binding_revision):
            raise Rejected("identity_binding_denied", 403)
        return data

    @router.get("/status")
    def status(request: Request):
        return {**call(request, "status", Status), "management": manage(), "manage_tools": managed_tools(),
                **({"chat_settings": True} if manage() and os.getenv("RADHOUSE_AGENT_PLUGIN_SETTINGS") == "1" else {})}

    @router.get("/skills")
    def skills(request: Request):
        return call(request, "skill_list", SkillList)

    @router.post("/skills")
    def install(request: Request, body: Skill):
        with changing:
            authorize(request)
            if not manage():
                raise Rejected("managed_by_host", 403)
            item = body.model_dump()
            if len(json.dumps(item, ensure_ascii=False).encode()) > 60_000:
                raise Rejected("invalid_skill", 422)
            result = call(request, "skill_create", SkillReceipt, skill=item)
            if result["name"] != body.name:
                raise Rejected("skill_unverified", 503)
            return result

    @router.get("/grants")
    def tool_grants(request: Request):
        authorize(request)
        return {"grants": grants(path, file)}

    @router.post("/permissions")
    def permissions(request: Request, body: Permission):
        with changing:
            recent(request)
            if not managed_tools():
                raise Rejected("managed_by_host", 403)
            current = _approved(file)
            new = [g for g in current if g != body.grant]
            if body.allow:
                new.append(body.grant)
                if not grants(path, requested=new):
                    raise Rejected("plugin_unavailable", 409)
            recent(request)
            _write_grants(file, new)
            return {"grants": new}

    @router.post("/plugins")
    def change(request: Request, body: Change):
        with changing:
            recent(request)
            if not manage():
                raise Rejected("managed_by_host", 403)
            if (body.action != "apply") != bool(body.name and body.sha):
                raise Rejected("invalid_request", 422)
            if body.name == "github-copilot" and body.action != "disable" and not body.provider_consent:
                raise Rejected("invalid_request", 422)
            result = call(request, "plugin", Result, action=body.action, name=body.name,
                          sha=body.sha, provider_consent=body.provider_consent)
            if body.action == "disable" and managed_tools():
                current = _approved(file)
                _write_grants(file, [g for g in current if not g.startswith(body.name + "@")])
            return result

    @router.get("/marketplace")
    def search(request: Request, query: str = Query("", max_length=100),
               offset: int = Query(0, ge=0, le=100000), installed: bool = False):
        result = call(request, "catalog", Catalog, query=query, offset=offset, installed=installed)
        if managed_tools():
            result["approved"] = _approved(file)
        return result

    def local_fields(body):
        key = body.key.get_secret_value() if body.key is not None else ""
        return {"address": body.address, "saved": body.saved, "key": key}

    @router.post("/local/models")
    def local_models(request: Request, body: LocalQuery):
        return call(request, "local_models", LocalModels, **local_fields(body))

    @router.post("/local")
    def local(request: Request, body: LocalChoice):
        return call(request, "local", DefaultModel, model=body.model, **local_fields(body))

    @router.post("/connect")
    def connect(request: Request, body: Connect):
        key = body.key.get_secret_value() if body.key is not None else ""
        subscription = body.name in {"chatgpt","google-ultra","nous","grok","copilot"}
        if ((subscription and key) or (not subscription and
                (not 8 <= len(key) <= 2048 or not key.isascii() or not key.isprintable() or " " in key))):
            raise Rejected("invalid_request", 422)
        return call(request, "connect", Result, name=body.name, model=body.model, key=key)

    @router.post("/callback")
    def callback(request: Request, body: Callback):
        url = body.url.get_secret_value()
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{4,5}/oauth2callback\?[!-~]{1,4048}", url):
            raise Rejected("invalid_request", 422)
        return call(request, "callback", Result, id=body.id, url=url)

    @router.post("/poll")
    def poll(request: Request, body: Ticket):
        return call(request, "poll", Result, id=body.id)

    @router.post("/cancel")
    def cancel(request: Request, body: Ticket):
        return call(request, "cancel", Result, id=body.id)

    return router
