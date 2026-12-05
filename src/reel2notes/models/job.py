from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class Stage(StrEnum):
    TRANSCRIBE = "transcribe"
    FRAMES = "frames"
    OCR = "ocr"
    UNDERSTAND = "understand"
    RESOLVE = "resolve"
    WRITE = "write"
    VERIFY = "verify"
    PUBLISH = "publish"


# Fixed pipeline order. Phase 1 registers processors for transcribe + write;
# later phases register the rest and slot into this chain.
STAGE_ORDER: tuple[Stage, ...] = (
    Stage.TRANSCRIBE,
    Stage.FRAMES,
    Stage.OCR,
    Stage.UNDERSTAND,
    Stage.RESOLVE,
    Stage.WRITE,
    Stage.VERIFY,
    Stage.PUBLISH,
)


def stage_index(stage: Stage) -> int:
    return STAGE_ORDER.index(stage)


def stages_after(stage: Stage) -> tuple[Stage, ...]:
    """Stages strictly after `stage` in pipeline order. Pure logic."""
    return STAGE_ORDER[stage_index(stage) + 1 :]


def previous_stage(stage: Stage, order: tuple[Stage, ...] = STAGE_ORDER) -> Stage | None:
    """Immediate predecessor of `stage` within `order`, or None if first. Pure logic."""
    if stage not in order:
        return None
    idx = order.index(stage)
    return order[idx - 1] if idx > 0 else None


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


# Pure state machine. SUCCEEDED is terminal via normal transitions; explicit
# requeue/reset operations (db.reset_video / db.requeue_stage) may reset it.
_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.PENDING: frozenset({JobStatus.RUNNING}),
    JobStatus.RUNNING: frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.PENDING}),
    JobStatus.FAILED: frozenset({JobStatus.RUNNING, JobStatus.PENDING}),
    JobStatus.SUCCEEDED: frozenset(),
}


def can_transition(current: JobStatus, target: JobStatus) -> bool:
    return target in _TRANSITIONS[current]


class InvalidTransition(RuntimeError):
    """Raised when a stage status transition is not allowed."""


class Video(BaseModel):
    sha256: str = Field(min_length=64, max_length=64)
    path: str
    added_at: str
    status: str = "ingested"
    error: str | None = None
    caption: str = ""


class StageRun(BaseModel):
    id: int
    sha256: str
    stage: Stage
    status: JobStatus
    started_at: str | None = None
    finished_at: str | None = None
    attempts: int = 0
    error: str | None = None
    logs: str | None = None
