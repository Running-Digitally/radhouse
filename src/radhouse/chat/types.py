"""Shared bounded error, attachment, auth, and runtime types for Radhouse chat."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
from typing import Literal


class Rejected(Exception):
    """A bounded, public error code; never a vendor payload or credential."""

    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code, self.status = code, status


@dataclass(frozen=True)
class InputFile:
    name: str
    content: str
    media_type: str = "text/plain"
    encoding: Literal["utf-8", "base64"] = "utf-8"
    sha256: str | None = None

    def bytes(self) -> bytes:
        if self.encoding == "utf-8":
            return self.content.encode("utf-8")
        if self.encoding == "base64":
            try:
                return base64.b64decode(self.content, validate=True)
            except ValueError:
                raise Rejected("invalid_input_files", 422) from None
        raise Rejected("invalid_input_files", 422)

    @property
    def is_image(self) -> bool:
        return self.media_type in {"image/png", "image/jpeg", "image/webp"}


@dataclass(frozen=True)
class AuthContext:
    principal_id: str
    channel: str
    subject: str
    assurance_until: datetime | None = None


class RuntimeFailure(Exception):
    """A bounded runtime failure code with no vendor response or credential."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RuntimeGuidanceReceipt:
    run_id: str
    control_id: str
    input_sha256: str
    accepted: bool
    state: Literal["accepted", "applied", "too_late", "not_applied", "unknown"]
    revision: int
    reason: str | None = None
    checkpoint_id: str | None = None
    api_request_id: str | None = None


@dataclass(frozen=True)
class RuntimeActivity:
    """One sanitized, pollable runtime activity snapshot."""

    run_id: str
    event: str
    label: str
    occurred_at: int
