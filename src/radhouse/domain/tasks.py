# TEMP-WAVE2-DELETE: Wave-1 import shim for parallel branches (hermes-unfork, browser-dw3).
# Wave 2 deletes src/radhouse/domain/ after updating remaining imports to radhouse.chat.types.
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from radhouse.chat.types import (
    InputFile,
    Rejected,
    RuntimeActivity,
    RuntimeFailure,
    RuntimeGuidanceReceipt,
)

__all__ = [
    "Attempt",
    "InputFile",
    "Rejected",
    "RuntimeActivity",
    "RuntimeCapabilities",
    "RuntimeDispatch",
    "RuntimeFailure",
    "RuntimeGuidanceReceipt",
    "RuntimeResult",
    "Task",
    "runtime_images",
    "runtime_input",
]


@dataclass(frozen=True)
class Task:  # TEMP-WAVE2-DELETE
    task_id: str = ""
    brief: str = ""
    files: tuple[InputFile, ...] = ()
    previous_result: str | None = None
    output_contract: str | None = None


@dataclass(frozen=True)
class Attempt:  # TEMP-WAVE2-DELETE
    attempt_id: str = ""
    task_id: str = ""
    generation: int = 0
    worker_id: str = ""


@dataclass(frozen=True)
class RuntimeCapabilities:  # TEMP-WAVE2-DELETE
    runtime_revision: str = ""
    idempotency_retention_seconds: int = 0
    guidance_receipts: bool = False


@dataclass(frozen=True)
class RuntimeDispatch:  # TEMP-WAVE2-DELETE
    run_id: str = ""
    session_id: str = ""
    provider_binding: str = ""
    runtime_revision: str = ""
    submitted_at: datetime | None = None
    retention_until: datetime | None = None


@dataclass(frozen=True)
class RuntimeResult:  # TEMP-WAVE2-DELETE
    state: Literal["running", "completed", "failed", "cancelled", "unknown"] = "unknown"
    content: str | None = None
    permission_request: dict | None = None
    guidance_receipts: tuple[RuntimeGuidanceReceipt, ...] | None = None
    guidance_terminal: bool = False
    activity: RuntimeActivity | None = None
    observation_sequence: int | None = None


def runtime_input(task: Task) -> str:  # TEMP-WAVE2-DELETE
    return task.brief


def runtime_images(task: Task) -> tuple[InputFile, ...]:  # TEMP-WAVE2-DELETE
    return tuple(f for f in task.files if f.is_image)
