from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, get_stage_run, mark_running, mark_succeeded
from reel2notes.models.job import JobStatus, Stage, Video
from reel2notes.stages.pipeline import (
    PROCESSORS,
    ProcessOutcome,
    StageContext,
    UnknownStage,
    active_order,
    backoff_seconds,
    register_processor,
    run_stage,
)
from reel2notes.stages.transcribe import TranscribeProcessor  # noqa: F401 - register
from reel2notes.stages.write import WriteProcessor  # noqa: F401 - register

SHA = "d" * 64
SHA2 = "e" * 64


def test_backoff_seconds_pure() -> None:
    assert backoff_seconds(1, 1.0, 30.0) == 1.0
    assert backoff_seconds(2, 1.0, 30.0) == 2.0
    assert backoff_seconds(3, 1.0, 30.0) == 4.0
    assert backoff_seconds(4, 1.0, 30.0) == 8.0
    assert backoff_seconds(99, 1.0, 30.0) == 30.0  # capped
    assert backoff_seconds(1, 0.0, 30.0) == 0.0
    assert backoff_seconds(0, 1.0, 30.0) == 1.0  # max(0, attempt-1)


def test_active_order_registered() -> None:
    order = active_order()
    assert order == (
        Stage.TRANSCRIBE, Stage.FRAMES, Stage.OCR, Stage.UNDERSTAND, Stage.RESOLVE,
        Stage.WRITE, Stage.VERIFY, Stage.PUBLISH,
    )


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {
                "inbox": str(tmp_path / "inbox"),
                "cache": str(tmp_path / "cache"),
                "vault": str(tmp_path / "vault"),
                "database": str(tmp_path / "db.sqlite"),
            },
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "m"},
        }
    )


@dataclass
class FakeProcessor:
    stage: Stage
    behavior: str = "ok"
    setups: int = 0
    teardowns: int = 0
    calls: list[str] = field(default_factory=list)
    requires: tuple[Stage, ...] | None = None

    def setup(self, ctx: StageContext) -> None:
        self.setups += 1

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        self.calls.append(video.sha256)
        if self.behavior == "fail":
            raise RuntimeError("kaput")
        if self.behavior == "fail_once":
            if self.calls.count(video.sha256) == 1:
                raise RuntimeError("first try fails")
        return ProcessOutcome(skipped=(self.behavior == "skipped"))

    def teardown(self, ctx: StageContext) -> None:
        self.teardowns += 1


def _register_fake(stage: Stage, **kw: object) -> FakeProcessor:
    proc = FakeProcessor(stage=stage, **kw)  # type: ignore[arg-type]
    PROCESSORS[stage] = proc  # type: ignore[assignment]
    return proc


def _silent() -> SimpleNamespace:
    return SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)


@pytest.fixture()
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = connect(tmp_path / "t.db")
    add_video(c, SHA, "a.mp4", added_at="2026-01-01T00:00:00+00:00")
    add_video(c, SHA2, "b.mp4", added_at="2026-01-02T00:00:00+00:00")
    return c


@pytest.fixture(autouse=True)
def _restore_processors() -> object:
    snapshot = dict(PROCESSORS)
    try:
        yield
    finally:
        PROCESSORS.clear()
        PROCESSORS.update(snapshot)


def test_run_stage_processes_whole_batch_once(conn: sqlite3.Connection, tmp_path: Path) -> None:
    proc = _register_fake(Stage.TRANSCRIBE, behavior="ok")
    try:
        result = run_stage(
            Stage.TRANSCRIBE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None
        )
    finally:
        PROCESSORS.pop(Stage.TRANSCRIBE, None)
    assert result.processed == 2 and result.failed == 0
    assert sorted(proc.calls) == [SHA, SHA2]
    assert proc.setups == 1 and proc.teardowns == 1
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
    assert get_stage_run(conn, SHA2, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]


def test_run_stage_previous_stage_must_be_done(conn: sqlite3.Connection, tmp_path: Path) -> None:
    # register transcribe + write; write requires transcribe succeeded
    _register_fake(Stage.TRANSCRIBE, behavior="ok")
    wproc = _register_fake(Stage.WRITE, behavior="ok", requires=(Stage.TRANSCRIBE,))
    try:
        # write first: nothing runnable (transcribe not done), no setup called
        res = run_stage(Stage.WRITE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None)
        assert res.processed == 0 and wproc.setups == 0 and wproc.calls == []
        # then transcribe batch, then write batch
        run_stage(Stage.TRANSCRIBE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None)
        res = run_stage(Stage.WRITE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None)
        assert res.processed == 2 and wproc.setups == 1
    finally:
        PROCESSORS.pop(Stage.TRANSCRIBE, None)
        PROCESSORS.pop(Stage.WRITE, None)


def test_run_stage_retries_failed_with_backoff_until_max_attempts(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    proc = _register_fake(Stage.TRANSCRIBE, behavior="fail")
    sleeps: list[float] = []
    try:
        result = run_stage(
            Stage.TRANSCRIBE, _cfg(tmp_path), conn, _silent(), sleep=sleeps.append
        )
    finally:
        PROCESSORS.pop(Stage.TRANSCRIBE, None)
    # max_attempts=3 default; each video attempted 3x, batch order preserved
    assert result.failed == 6  # 2 videos x 3 attempts
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).attempts == 3  # type: ignore[union-attr]
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.FAILED  # type: ignore[union-attr]
    assert len(sleeps) >= 1 and sleeps == sorted(sleeps)  # backoff non-decreasing
    err = get_stage_run(conn, SHA, Stage.TRANSCRIBE).error
    assert err is not None and "kaput" in err  # error text stored


def test_run_stage_failed_once_then_succeeds(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _register_fake(Stage.TRANSCRIBE, behavior="fail_once")
    try:
        result = run_stage(
            Stage.TRANSCRIBE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None
        )
    finally:
        PROCESSORS.pop(Stage.TRANSCRIBE, None)
    assert result.failed == 2  # each video's first attempt
    assert result.processed == 2  # retried in same run_stage call
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]


def test_run_stage_skipped_counted(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _register_fake(Stage.TRANSCRIBE, behavior="skipped")
    try:
        result = run_stage(Stage.TRANSCRIBE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None)
    finally:
        PROCESSORS.pop(Stage.TRANSCRIBE, None)
    assert result.skipped == 2 and result.processed == 0


def test_run_stage_nothing_to_do_no_setup(conn: sqlite3.Connection, tmp_path: Path) -> None:
    proc = _register_fake(Stage.TRANSCRIBE, behavior="ok")
    try:
        mark_running(conn, SHA, Stage.TRANSCRIBE)
        mark_succeeded(conn, SHA, Stage.TRANSCRIBE)
        mark_running(conn, SHA2, Stage.TRANSCRIBE)
        mark_succeeded(conn, SHA2, Stage.TRANSCRIBE)
        result = run_stage(Stage.TRANSCRIBE, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None)
    finally:
        PROCESSORS.pop(Stage.TRANSCRIBE, None)
    assert result.processed == 0 and proc.setups == 0 and proc.teardowns == 0


def test_unknown_stage_raises(conn: sqlite3.Connection, tmp_path: Path) -> None:
    PROCESSORS.pop(Stage.PUBLISH, None)
    with pytest.raises(UnknownStage):
        run_stage(Stage.PUBLISH, _cfg(tmp_path), conn, _silent(), sleep=lambda s: None)
