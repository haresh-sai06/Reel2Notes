from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from reel2notes.config import AppConfig
from reel2notes.db import (
    mark_failed,
    mark_running,
    mark_succeeded,
    select_runnable,
)
from reel2notes.models.job import STAGE_ORDER, Stage, Video, previous_stage
from reel2notes.stages.common import StageResult, free_gpu_memory, stage_span
from reel2notes.ui.events import bus


class UnknownStage(RuntimeError):
    """No processor registered for the requested stage."""


@dataclass
class StageContext:
    cfg: AppConfig
    conn: sqlite3.Connection
    logger: object
    resources: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProcessOutcome:
    """Per-video result. skipped=True means output already cached."""

    skipped: bool = False
    logs: str | None = None


class StageProcessor(Protocol):
    stage: Stage
    # Optional explicit prerequisites. None -> previous registered stage in order.
    requires: tuple[Stage, ...] | None

    def setup(self, ctx: StageContext) -> None: ...

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome: ...

    def teardown(self, ctx: StageContext) -> None: ...


PROCESSORS: dict[Stage, StageProcessor] = {}


def register_processor(processor: StageProcessor) -> StageProcessor:
    PROCESSORS[processor.stage] = processor
    return processor


def active_order() -> tuple[Stage, ...]:
    """Pipeline order restricted to stages with registered processors. Pure-ish."""
    return tuple(s for s in STAGE_ORDER if s in PROCESSORS)


def requires_of(stage: Stage, order: tuple[Stage, ...]) -> tuple[Stage, ...]:
    """Prerequisite stages that must be succeeded before `stage` is runnable."""
    proc = PROCESSORS.get(stage)
    explicit = getattr(proc, "requires", None)
    if explicit is not None:
        return tuple(explicit)
    prev = previous_stage(stage, order)
    return (prev,) if prev is not None else ()


def backoff_seconds(attempt: int, base: float, cap: float) -> float:
    """Simple exponential backoff: base * 2**(attempt-1), capped. Pure logic."""
    return min(cap, base * (2.0 ** max(0, attempt - 1)))


def run_stage(
    stage: Stage,
    cfg: AppConfig,
    conn: sqlite3.Connection,
    logger: object,
    *,
    max_attempts: int | None = None,
    base_backoff_seconds: float | None = None,
    backoff_cap_seconds: float | None = None,
    only_sha256: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> StageResult:
    """Run one stage across the whole batch.

    Selects every video whose previous (registered) stage is succeeded and
    whose current stage is pending or failed with attempts < max_attempts,
    processes them all (retrying failed ones with backoff), then returns.
    One stage at a time; setup once; teardown once; GPU freed after.
    """
    if stage not in PROCESSORS:
        raise UnknownStage(f"no processor registered for stage {stage!r}")
    stage_cfg = cfg.stages
    max_attempts = max_attempts if max_attempts is not None else stage_cfg.max_attempts
    base = base_backoff_seconds if base_backoff_seconds is not None else stage_cfg.base_backoff_seconds
    cap = backoff_cap_seconds if backoff_cap_seconds is not None else stage_cfg.backoff_cap_seconds

    result = StageResult(stage=str(stage))
    info = getattr(logger, "info", None)

    order = active_order()
    requires = requires_of(stage, order)

    # `resolve` needs sequenced sub-batches across models (one GPU model at a
    # time); it has its own runner instead of per-video `_attempt`.
    if stage == Stage.RESOLVE:
        from reel2notes.stages.resolve import run_resolve_stage

        return run_resolve_stage(
            cfg, conn, logger, max_attempts=max_attempts, only_sha256=only_sha256, sleep=sleep
        )

    if stage == Stage.WRITE and type(PROCESSORS.get(stage)).__name__ == "WriteProcessor":
        from reel2notes.stages.writing import run_write_stage

        return run_write_stage(
            cfg, conn, logger, max_attempts=max_attempts, only_sha256=only_sha256, sleep=sleep
        )

    with stage_span(logger, stage):
        runnable: list[Video] = select_runnable(conn, stage, requires, max_attempts, only_sha256)
        if not runnable:
            if callable(info):
                info("nothing_to_do", stage=str(stage))
            return result

        proc = PROCESSORS[stage]
        ctx = StageContext(cfg=cfg, conn=conn, logger=logger)
        proc.setup(ctx)
        round_no = 0
        try:
            while runnable:
                round_no += 1
                failed_this_round = False
                for video in runnable:
                    ok = _attempt(ctx, proc, stage, video, result)
                    failed_this_round = failed_this_round or not ok
                runnable = select_runnable(conn, stage, requires, max_attempts, only_sha256)
                if runnable and failed_this_round:
                    sleep(backoff_seconds(round_no, base, cap))
        finally:
            _safe_teardown(proc, ctx)
            free_gpu_memory(logger)

    return result


def run_all(
    cfg: AppConfig,
    conn: sqlite3.Connection,
    logger: object,
    *,
    only_sha256: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[StageResult]:
    """Run every registered stage in pipeline order; GPU freed between stages."""
    results: list[StageResult] = []
    for stage in active_order():
        results.append(run_stage(stage, cfg, conn, logger, only_sha256=only_sha256, sleep=sleep))
        free_gpu_memory(logger)  # no model swapping: one GPU model at a time
    return results


def _attempt(
    ctx: StageContext,
    proc: StageProcessor,
    stage: Stage,
    video: Video,
    result: StageResult,
) -> bool:
    logger = ctx.logger
    info = getattr(logger, "info", None)
    warning = getattr(logger, "warning", None)
    sha256 = video.sha256
    logs: str | None = None
    try:
        mark_running(ctx.conn, sha256, stage)
        if callable(info):
            info("job_started", stage=str(stage), sha256=sha256, source_file=video.path)
        bus.emit(
            {
                "type": "job_started",
                "sha256": sha256,
                "stage": str(stage),
                "source_file": video.path,
                "ts": time.time(),
            }
        )
        outcome = proc.process(ctx, video)
        # Capture stdout/stderr logs from the stage process
        logs = getattr(outcome, "logs", None)
    except Exception as exc:  # noqa: BLE001 - mark failed, keep batch going
        reason = f"{type(exc).__name__}: {exc}"
        # Use the error reason as logs so users can see what went wrong
        logs = logs or reason
        _safe_mark_failed(ctx.conn, sha256, stage, reason, logs or None)
        result.failed += 1
        bus.emit(
            {
                "type": "job_failed",
                "sha256": sha256,
                "stage": str(stage),
                "source_file": video.path,
                "reason": reason,
                "ts": time.time(),
            }
        )
        if callable(warning):
            warning("job_failed", stage=str(stage), sha256=sha256, source_file=video.path, reason=reason)
        return False
    mark_succeeded(ctx.conn, sha256, stage, logs or None)
    if outcome.skipped:
        result.skipped += 1
        bus.emit(
            {
                "type": "job_skipped_cached",
                "sha256": sha256,
                "stage": str(stage),
                "source_file": video.path,
                "ts": time.time(),
            }
        )
        if callable(info):
            info("job_skipped_cached", stage=str(stage), sha256=sha256, source_file=video.path)
    else:
        result.processed += 1
        bus.emit(
            {
                "type": "job_succeeded",
                "sha256": sha256,
                "stage": str(stage),
                "source_file": video.path,
                "ts": time.time(),
            }
        )
        if callable(info):
            info("job_succeeded", stage=str(stage), sha256=sha256, source_file=video.path)
    return True


def _safe_mark_failed(conn: sqlite3.Connection, sha256: str, stage: Stage, reason: str, logs: str | None = None) -> None:
    try:
        mark_failed(conn, sha256, stage, error=reason, logs=logs)
    except Exception:  # noqa: BLE001 - never mask original error
        pass


def _safe_teardown(proc: StageProcessor, ctx: StageContext) -> None:
    try:
        proc.teardown(ctx)
    except Exception as exc:  # noqa: BLE001 - cleanup must never crash
        warning = getattr(ctx.logger, "warning", None)
        if callable(warning):
            warning("teardown_failed", stage=str(proc.stage), error=str(exc))
