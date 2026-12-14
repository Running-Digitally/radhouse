"""Document reads and text sharing, authorized by a saved turn rather than model claims."""
import base64
import asyncio
from dataclasses import asdict
import hashlib
import hmac
import json
from pathlib import PurePath
import re
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .types import Rejected
from radhouse.integrations.hermes import HermesGatewayError
from .attachments import AUDIO, OFFICE, FILE_ID, classify, validate_name
from .document_access import DocumentAccess

IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
CATALOG_PAGE = 16


class DocumentCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: Annotated[str, Field(pattern=IDENTIFIER)]
    session_id: Annotated[str, Field(pattern=IDENTIFIER)]
    dispatch_key: Annotated[str, Field(pattern=IDENTIFIER)]
    file_id: Annotated[str, Field(pattern=FILE_ID.pattern)] | None = None
    query: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    locator: Annotated[str, Field(max_length=1024)] | None = None
    cursor: Annotated[str, Field(max_length=4096)] | None = None


class FileContentCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: Annotated[str, Field(pattern=IDENTIFIER)]
    session_id: Annotated[str, Field(pattern=IDENTIFIER)]
    dispatch_key: Annotated[str, Field(pattern=IDENTIFIER)]
    file_id: Annotated[str, Field(pattern=FILE_ID.pattern)]
    offset: Annotated[int, Field(ge=0, lt=2**53)]


class FileShareCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: Annotated[str, Field(pattern=IDENTIFIER)]
    session_id: Annotated[str, Field(pattern=IDENTIFIER)]
    dispatch_key: Annotated[str, Field(pattern=IDENTIFIER)]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    content: str


class ProfileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target: Literal["soul", "user", "memory"]
    action: Literal["read", "append", "patch", "undo"]
    revision: str | None = Field(default=None, pattern="^[a-f0-9]{24}$")
    old_text: str | None = Field(default=None, max_length=8192)
    text: str | None = Field(default=None, max_length=8192)


class ProfileCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: Annotated[str, Field(pattern=IDENTIFIER)]
    session_id: Annotated[str, Field(pattern=IDENTIFIER)]
    dispatch_key: Annotated[str, Field(pattern=IDENTIFIER)]
    edit: ProfileEdit


class PluginEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    action: Literal["inspect", "save"]
    revision: str | None = Field(default=None, pattern="^[a-f0-9]{24}$")
    key: str | None = Field(default=None, pattern="^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
    value: str | int | float | bool | dict[str, str] | None = None


class PluginCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: Annotated[str, Field(pattern=IDENTIFIER)]
    session_id: Annotated[str, Field(pattern=IDENTIFIER)]
    dispatch_key: Annotated[str, Field(pattern=IDENTIFIER)]
    edit: PluginEdit


class DocumentBridge:
    profile_socket = settings_socket = inference = None

    def __init__(self, store, hermes, *, owner_id, clock=time.time):
        self.store, self.hermes, self.owner_id, self.clock = store, hermes, owner_id, clock

    def grant(self, token):
        if type(token) is not str or TOKEN.fullmatch(token) is None:
            raise Rejected("document_access_denied", 403)
        grant = self.store.document_grant(token, self.clock())
        if grant["owner"] != self.owner_id or not {"document_read", "document_search"} <= set(grant["allowed_tools"]):
            raise Rejected("document_access_denied", 403)
        return grant

    def _authorize(self, token, call):
        grant = self.grant(token)
        is_pre_attach = (
            call.run_id.startswith("adm_")
            and bool(getattr(self.hermes, "has_sidecar", False))
        )
        if grant["session_id"] != call.session_id or grant["dispatch_key"] != call.dispatch_key:
            raise Rejected("document_access_denied", 403)
        if not is_pre_attach and (
            grant["bound_run_id"] not in (None, call.run_id)
            or grant["run_id"] not in (None, call.run_id)
        ):
            raise Rejected("document_access_denied", 403)
        try:
            run = self.hermes.status(call.run_id)
        except HermesGatewayError as exc:
            if is_pre_attach and exc.code == "runtime_run_missing":
                raise Rejected("document_access_denied", 403) from None
            raise Rejected("document_runtime_unavailable", 503) from None
        if is_pre_attach:
            # If the real Hermes run_id is already recorded on the turn or corroborated by sidecar,
            # verify against that real run so terminal/cancelled runs still fail closed.
            target_run_id = grant["run_id"] or (None if run.run_id.startswith("adm_") else run.run_id)
            if target_run_id is not None and run.run_id != target_run_id:
                try:
                    run = self.hermes.status(target_run_id)
                except HermesGatewayError as exc:
                    if exc.code == "runtime_run_missing":
                        raise Rejected("document_access_denied", 403) from None
                    raise Rejected("document_runtime_unavailable", 503) from None
            if grant["bound_run_id"] not in (None, run.run_id) or grant["run_id"] not in (None, run.run_id):
                if not (run.run_id == call.run_id and grant["run_id"] is None and grant["bound_run_id"] is None):
                    raise Rejected("document_access_denied", 403)
        elif run.run_id != call.run_id:
            raise Rejected("document_access_denied", 403)
        if (
            run.session_id != call.session_id
            or run.dispatch_key != call.dispatch_key
            or run.status not in {"queued", "running", "waiting_for_approval"}
            or run.allowed_tools is None
            or set(run.allowed_tools) != set(grant["allowed_tools"])
        ):
            raise Rejected("document_access_denied", 403)
        if not run.run_id.startswith("adm_"):
            self.store.bind_document_grant(token, run.run_id, call.session_id, call.dispatch_key, self.clock())
        return grant

    @staticmethod
    def _catalog_signature(token, value):
        return hmac.new(token.encode(), json.dumps(value, sort_keys=True, separators=(",", ":"),
            allow_nan=False).encode(), hashlib.sha256).hexdigest()

    def _catalog(self, token, grant, cursor):
        position = 0
        if cursor is not None:
            try:
                value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
                if type(value) is not dict or set(value) != {"body", "signature"}:
                    raise ValueError()
                body, signature = value["body"], value["signature"]
                if (type(body) is not dict or set(body) != {"kind", "offset"} or body["kind"] != "catalog"
                        or type(body["offset"]) is not int or not 0 <= body["offset"] <= len(grant["files"])
                        or type(signature) is not str or re.fullmatch(r"[a-f0-9]{64}", signature) is None
                        or not hmac.compare_digest(signature, self._catalog_signature(token, body))):
                    raise ValueError()
                position = body["offset"]
            except (ValueError, TypeError, RecursionError):
                raise Rejected("document_cursor_invalid", 422) from None
        files = tuple(grant["files"])
        selected = files[position:position + CATALOG_PAGE]
        access = self._access(token, grant, selected)
        next_position = position + len(selected)
        next_cursor = None
        if next_position < len(files):
            body = {"kind": "catalog", "offset": next_position}
            next_cursor = base64.urlsafe_b64encode(json.dumps(
                {"body": body, "signature": self._catalog_signature(token, body)}, separators=(",", ":")).encode()).decode()
        return {"kind": "catalog", "files": access.catalog(), "next_cursor": next_cursor,
                "complete": next_cursor is None}

    def _access(self, token, grant, files=None):
        def resolve(owner, file_id):
            original = self.store.upload(owner, file_id)
            # Bind the upload receipt to this grant. DocumentAccess separately
            # verifies the opened original before returning consumed passages.
            if original.sha256 != grant["files"][file_id]:
                raise Rejected("document_source_changed", 409)
            return original
        return DocumentAccess(resolve, owner=grant["owner"],
            file_ids=frozenset(grant["files"] if files is None else files), cursor_key=token.encode())

    def execute(self, token, call, operation):
        grant = self._authorize(token, call)
        if operation == "search":
            if call.file_id is None or call.query is None or call.locator is not None:
                raise Rejected("document_query_invalid", 422)
            result = {"kind": "passages", **asdict(self._access(token, grant).search(
                call.file_id, call.query, call.cursor))}
        elif operation == "read":
            if call.query is not None or call.file_id is None and call.locator is not None:
                raise Rejected("document_locator_invalid", 422)
            result = self._catalog(token, grant, call.cursor) if call.file_id is None else {
                "kind": "passages", **asdict(self._access(token, grant).read(call.file_id, call.locator, call.cursor))}
        else:
            raise Rejected("invalid_request", 422)
        # Cancellation/expiry during a parser read must not release a stale result.
        self._authorize(token, call)
        return result

    def content(self, token, call):
        grant = self._authorize(token, call)
        if "browser_upload" not in grant["allowed_tools"] or call.file_id not in grant["files"]:
            raise Rejected("document_access_denied", 403)
        original = self.store.assistant_upload(self.owner_id, call.file_id)
        if original.sha256 != grant["files"][call.file_id] or call.offset > original.size:
            raise Rejected("document_access_denied", 403)
        with original.open() as stream:
            stream.seek(call.offset)
            data = stream.read(32768)
        self._authorize(token, call)
        return {"file_id": call.file_id, "name": original.name, "size": original.size,
                "sha256": original.sha256, "offset": call.offset, "data": base64.b64encode(data).decode()}

    def _active_grant(self, token, call, tool, socket):
        self._authorize(token, call)
        grant = self.grant(token)
        if (not socket or tool not in grant["allowed_tools"]
                or not grant["bound_run_id"] or grant["bound_run_id"] != grant["run_id"]):
            raise Rejected("document_access_denied", 403)
        return grant

    def plugin_settings(self, token, call):
        from .connections import exchange, manage

        def authorized():
            if not manage():
                raise Rejected("document_access_denied", 403)
            return self._active_grant(token, call, "radhouse_plugin_settings", self.settings_socket)

        scope = self.store.plugin_request(authorized())
        edit = call.edit
        result = {"kind": "plugin_settings"}
        if edit.action == "save" and not (scope["save"] and edit.revision and edit.key and edit.value is not None):
            return {**result, "error": "explicit_configuration_required"}
        if scope["name"] == "advanced-delegation":
            options = self.inference.options() if self.inference else {}
            models = [{"provider": row["provider"], "model": row["id"]} for row in options.get("models", [])
                      if row.get("available") and row.get("provider")]
            if edit.action == "inspect":
                result["available_models"] = models[:100]
            elif edit.key == "route" and (not isinstance(edit.value, dict)
                    or {k: edit.value.get(k) for k in ("provider", "model")} not in models):
                return {**result, "error": "model_unavailable"}
            authorized()
        try:
            response = exchange(self.settings_socket, {"op": "plugin_settings", "name": scope["name"],
                                "edit": edit.model_dump(exclude_none=True)})
            if isinstance(response, dict) and set(response) <= {
                    "plugin", "fields", "version", "revision", "delegation", "key",
                    "state", "reload_may_be_required", "error"}:
                return {**result, **response}
        except (OSError, ValueError, RecursionError):
            pass
        return {**result, "error": "plugin_settings_unavailable"}

    def profile(self, token, call):
        from .connections import exchange

        grant = self._active_grant(token, call, "radhouse_profile", self.profile_socket)
        edit = call.edit
        permission = self.store.profile_permission(grant)
        if edit.action != "read":
            required = "undo" if edit.action == "undo" else "edit"
            if edit.target != "soul" or permission != required:
                return {"kind": "profile", "error": "owner_request_required"}
            if (not edit.revision or (required == "edit" and edit.text is None)
                    or (edit.action == "patch" and not edit.old_text)):
                return {"kind": "profile", "error": "read_first_or_missing_arguments"}
        try:
            result = exchange(self.profile_socket, {"op": "agent_profile", "edit": edit.model_dump(exclude_none=True),
                              "permission": permission, "session_id": grant["session_id"],
                              "dispatch_key": grant["dispatch_key"]})
            if isinstance(result, dict) and set(result) <= {
                    "file", "text", "state", "revision", "refresh_requested", "error"}:
                return {"kind": "profile", **result}
        except (ValueError, OSError, RecursionError):
            pass
        return {"kind": "profile", "error": "profile_unavailable"}

    def share(self, token, call):
        grant = self._authorize(token, call)
        effective_run_id = call.run_id
        if effective_run_id.startswith("adm_"):
            refreshed = self.grant(token)
            effective_run_id = refreshed.get("bound_run_id") or refreshed.get("run_id") or call.run_id
        if "file_share" not in grant["allowed_tools"] or effective_run_id.startswith("adm_"):
            raise Rejected("document_access_denied", 403)
        validate_name(call.name)
        # This tool creates UTF-8 text, not a binary artifact with a misleading
        # extension. Ordinary text/code/CSV/Markdown remain downloadable text.
        binary_extensions = set(OFFICE) | set(AUDIO) | {
            ".pdf", ".doc", ".xls", ".ppt", ".docm", ".xlsm", ".pptm", ".png", ".jpg", ".jpeg",
            ".webp", ".gif", ".heic", ".bmp", ".ico", ".tif", ".tiff", ".zip", ".gz", ".7z",
            ".rar", ".tar", ".epub", ".odt", ".ods", ".odp", ".exe", ".dmg", ".iso", ".mp4",
            ".mov", ".avi", ".mkv", ".mpeg", ".mpg", ".parquet", ".sqlite", ".sqlite3", ".db"}
        try:
            call.name.encode("utf-8")
            data = call.content.encode("utf-8")
        except UnicodeEncodeError:
            raise Rejected("shared_file_invalid", 422) from None
        if (PurePath(call.name).suffix.lower() in binary_extensions
                or any(ord(c) < 32 and c not in "\n\r\t" for c in call.content)
                or classify(call.name, data[:4096])[1] != "text"):
            raise Rejected("shared_file_text_required", 422)
        result = self.store.share_file(token, effective_run_id, call.session_id, call.dispatch_key,
            call.name, data, clock=self.clock, before_publish=lambda: self._authorize(token, call))
        return {"kind": "file", "file": result}


def create_document_router(bridge):
    router = APIRouter()

    async def execute(request, operation):
        header = request.headers.get("authorization", "")
        token = header[7:] if header.startswith("Bearer ") else ""
        grant = await asyncio.to_thread(bridge.grant, token)  # Deny before body or runtime probes.
        if operation == "plugin_settings" and (not bridge.settings_socket
                or "radhouse_plugin_settings" not in grant["allowed_tools"]):
            raise Rejected("document_access_denied", 403)
        if operation == "profile" and (not bridge.profile_socket or "radhouse_profile" not in grant["allowed_tools"]):
            raise Rejected("document_access_denied", 403)
        if operation == "share" and "file_share" not in grant["allowed_tools"]:
            raise Rejected("document_access_denied", 403)
        body = bytearray()
        async for chunk in request.stream():
            if operation != "share" and len(body) + len(chunk) > 16 * 1024:
                raise Rejected("invalid_request", 422)
            body.extend(chunk)
        try:
            schema = {"share": FileShareCall, "content": FileContentCall, "profile": ProfileCall,
                      "plugin_settings": PluginCall}.get(operation, DocumentCall)
            call = schema.model_validate_json(body)
        except ValidationError:
            raise Rejected("invalid_request", 422) from None
        # The app's async loop remains available for callback/cancel observations.
        if operation == "plugin_settings":
            return await asyncio.to_thread(bridge.plugin_settings, token, call)
        if operation == "profile":
            return await asyncio.to_thread(bridge.profile, token, call)
        if operation == "share":
            return await asyncio.to_thread(bridge.share, token, call)
        if operation == "content":
            return await asyncio.to_thread(bridge.content, token, call)
        return await asyncio.to_thread(bridge.execute, token, call, operation)

    @router.post("/internal/documents/search")
    async def search(request: Request):
        return await execute(request, "search")

    @router.post("/internal/documents/read")
    async def read(request: Request):
        return await execute(request, "read")

    @router.post("/internal/documents/share")
    async def share(request: Request):
        return await execute(request, "share")

    @router.post("/internal/documents/plugin_settings")
    async def plugin_settings(request: Request):
        return await execute(request, "plugin_settings")

    @router.post("/internal/documents/profile")
    async def profile(request: Request):
        return await execute(request, "profile")

    @router.post("/internal/documents/content")
    async def content(request: Request):
        return await execute(request, "content")

    return router
