from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from reel2notes.db import (
    add_video,
    connect,
    get_stage_run,
    get_video,
    list_stage_runs,
    mark_failed,
    mark_running,
    mark_succeeded,
    requeue_stage,
    reset_stale_running,
    reset_to_pending,
    reset_video,
    select_runnable,
)
from reel2notes.models.job import (
    STAGE_ORDER,
    InvalidTransition,
    JobStatus,
    Stage,
    can_transition,
    previous_stage,
    stage_index,
    stages_after,
)

SHA = "a" * 64
SHA2 = "b" * 64


@pytest.mark.parametrize(
    ("current", "target", "expected"),
    [
        (JobStatus.PENDING, JobStatus.RUNNING, True),
        (JobStatus.PENDING, JobStatus.SUCCEEDED, False),
        (JobStatus.PENDING, JobStatus.FAILED, False),
        (JobStatus.RUNNING, JobStatus.SUCCEEDED, True),
        (JobStatus.RUNNING, JobStatus.FAILED, True),
        (JobStatus.RUNNING, JobStatus.PENDING, True),
        (JobStatus.RUNNING, JobStatus.RUNNING, False),
        (JobStatus.FAILED, JobStatus.RUNNING, True),
        (JobStatus.FAILED, JobStatus.PENDING, True),
        (JobStatus.FAILED, JobStatus.SUCCEEDED, False),
        (JobStatus.SUCCEEDED, JobStatus.RUNNING, False),
        (JobStatus.SUCCEEDED, JobStatus.FAILED, False),
        (JobStatus.SUCCEEDED, JobStatus.PENDING, False),
    ],
)
def test_can_transition(current: JobStatus, target: JobStatus, expected: bool) -> None:
    assert can_transition(current, target) is expected


def test_stage_enum_and_order() -> None:
    assert [s.value for s in STAGE_ORDER] == [
        "transcribe",
        "frames",
        "ocr",
        "understand",
        "resolve",
        "write",
        "verify",
        "publish",
    ]
    assert stage_index(Stage.WRITE) == 5
    assert previous_stage(Stage.TRANSCRIBE) is None
    assert previous_stage(Stage.WRITE) == Stage.RESOLVE
    assert stages_after(Stage.WRITE) == (Stage.VERIFY, Stage.PUBLISH)
    assert stages_after(Stage.PUBLISH) == ()
    # active-order variant used by pipeline
    assert previous_stage(Stage.WRITE, (Stage.TRANSCRIBE, Stage.WRITE)) == Stage.TRANSCRIBE


def _conn(tmp_path: Path) -> sqlite3.Connection:
    return connect(tmp_path / "test.db")


def test_add_video_creates_pending_rows_for_all_stages(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    assert add_video(conn, SHA, "reel.mp4") is True
    runs = list_stage_runs(conn, SHA)
    assert len(runs) == len(STAGE_ORDER)
    assert all(r.status == JobStatus.PENDING and r.attempts == 0 for r in runs)
    v = get_video(conn, SHA)
    assert v is not None and v.status == "ingested" and v.path == "reel.mp4"


def test_dedup_same_hash_different_filename(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    assert add_video(conn, SHA, "reel.mp4") is True
    assert add_video(conn, SHA, "copy-of-reel.mp4") is False  # same hash, different name
    assert add_video(conn, SHA, "reel.mp4") is False
    assert len(conn.execute("SELECT * FROM videos").fetchall()) == 1
    # original path retained; duplicate ignored
    assert get_video(conn, SHA).path == "reel.mp4"  # type: ignore[union-attr]


def test_lifecycle_and_attempts(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "reel.mp4")
    stage = Stage.TRANSCRIBE
    run = mark_running(conn, SHA, stage)
    assert run.status == JobStatus.RUNNING and run.attempts == 1
    assert run.started_at is not None
    run = mark_succeeded(conn, SHA, stage)
    assert run.status == JobStatus.SUCCEEDED and run.finished_at is not None
    with pytest.raises(InvalidTransition):
        mark_failed(conn, SHA, stage, error="x")  # succeeded terminal
    with pytest.raises(InvalidTransition):
        mark_running(conn, SHA, stage)


def test_failed_stores_error_and_retry_resets(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "reel.mp4")
    mark_running(conn, SHA, Stage.TRANSCRIBE)
    run = mark_failed(conn, SHA, Stage.TRANSCRIBE, error="boom text")
    assert run.status == JobStatus.FAILED and run.error == "boom text" and run.attempts == 1
    assert get_video(conn, SHA).status == "failed"  # type: ignore[union-attr]

    # retry <sha>
    reset_count = reset_video(conn, SHA)
    assert reset_count == 1
    run = get_stage_run(conn, SHA, Stage.TRANSCRIBE)
    assert run is not None
    assert run.status == JobStatus.PENDING and run.attempts == 0 and run.error is None
    # can run again
    mark_running(conn, SHA, Stage.TRANSCRIBE)


def test_invalid_transition_pending_to_succeeded(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "reel.mp4")
    with pytest.raises(InvalidTransition):
        mark_succeeded(conn, SHA, Stage.TRANSCRIBE)


def test_requeue_stage_resets_stage_and_downstream(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "reel.mp4")
    # mark transcribe + write succeeded
    for stage in (Stage.TRANSCRIBE, Stage.WRITE, Stage.VERIFY):
        mark_running(conn, SHA, stage)
        mark_succeeded(conn, SHA, stage)
    count = requeue_stage(conn, Stage.WRITE)
    # write + verify + publish reset (stage itself + downstream); earlier stages untouched
    assert count == 3
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
    w = get_stage_run(conn, SHA, Stage.WRITE)
    assert w is not None and w.status == JobStatus.PENDING and w.attempts == 0
    assert get_stage_run(conn, SHA, Stage.VERIFY).status == JobStatus.PENDING  # type: ignore[union-attr]
    assert get_stage_run(conn, SHA, Stage.PUBLISH).status == JobStatus.PENDING  # type: ignore[union-attr]


def test_reset_to_pending_recovers_stale_success(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "reel.mp4")
    mark_running(conn, SHA, Stage.TRANSCRIBE)
    mark_succeeded(conn, SHA, Stage.TRANSCRIBE)
    reset_to_pending(conn, SHA, Stage.TRANSCRIBE)
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.PENDING  # type: ignore[union-attr]


def test_reset_stale_running(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "reel.mp4")
    mark_running(conn, SHA, Stage.TRANSCRIBE)
    assert reset_stale_running(conn) == 1
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.PENDING  # type: ignore[union-attr]
    assert reset_stale_running(conn) == 0


def test_select_runnable_gating(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "a.mp4", added_at="2026-01-01T00:00:00+00:00")
    add_video(conn, SHA2, "b.mp4", added_at="2026-01-02T00:00:00+00:00")

    # first stage: everyone pending
    sel = select_runnable(conn, Stage.TRANSCRIBE, None, max_attempts=3)
    assert [v.sha256 for v in sel] == [SHA, SHA2]

    # second stage requires previous succeeded
    sel = select_runnable(conn, Stage.WRITE, Stage.TRANSCRIBE, max_attempts=3)
    assert sel == []

    mark_running(conn, SHA, Stage.TRANSCRIBE)
    mark_succeeded(conn, SHA, Stage.TRANSCRIBE)
    sel = select_runnable(conn, Stage.WRITE, Stage.TRANSCRIBE, max_attempts=3)
    assert [v.sha256 for v in sel] == [SHA]


def test_select_runnable_failed_attempts_cutoff(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    add_video(conn, SHA, "a.mp4")
    # three failed attempts -> attempts == 3 -> no longer selected
    for _ in range(3):
        mark_running(conn, SHA, Stage.TRANSCRIBE)
        mark_failed(conn, SHA, Stage.TRANSCRIBE, error="x")
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).attempts == 3  # type: ignore[union-attr]
    assert select_runnable(conn, Stage.TRANSCRIBE, None, max_attempts=3) == []
    # failed with attempts < 3 IS selected
    reset_video(conn, SHA)
    mark_running(conn, SHA, Stage.TRANSCRIBE)
    mark_failed(conn, SHA, Stage.TRANSCRIBE, error="x")
    sel = select_runnable(conn, Stage.TRANSCRIBE, None, max_attempts=3)
    assert [v.sha256 for v in sel] == [SHA]


def test_legacy_phase1_jobs_migration(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    raw = sqlite3.connect(str(db))
    raw.executescript(
        """
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sha256 TEXT NOT NULL, source_file TEXT NOT NULL, stage TEXT NOT NULL,
            status TEXT NOT NULL, error TEXT, output_path TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE (sha256, stage)
        );
        """
    )
    raw.execute(
        "INSERT INTO jobs (sha256, source_file, stage, status, created_at, updated_at) "
        f"VALUES ('{SHA}', 'reel.mp4', 'transcribe', 'succeeded', 't0', 't1')"
    )
    raw.execute(
        "INSERT INTO jobs (sha256, source_file, stage, status, error, created_at, updated_at) "
        f"VALUES ('{SHA}', 'reel.mp4', 'write', 'failed', 'nope', 't0', 't1')"
    )
    raw.commit()
    raw.close()

    conn = connect(db)
    v = get_video(conn, SHA)
    assert v is not None and v.path == "reel.mp4"
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
    w = get_stage_run(conn, SHA, Stage.WRITE)
    assert w is not None and w.status == JobStatus.FAILED and w.error == "nope"
    # legacy table preserved, renamed
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "jobs_legacy" in tables and "jobs" not in tables
    # migration idempotent on reconnect
    conn.close()
    conn2 = connect(db)
    assert len(conn2.execute("SELECT * FROM videos").fetchall()) == 1
