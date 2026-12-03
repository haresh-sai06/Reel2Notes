from __future__ import annotations

from reel2notes.cli import render_status_table
from reel2notes.models.job import JobStatus, Stage, StageRun, Video

SHA = "a" * 64


def _run(stage: Stage, status: JobStatus, attempts: int = 0) -> StageRun:
    return StageRun(id=1, sha256=SHA, stage=stage, status=status, attempts=attempts)


def test_render_status_table() -> None:
    v = Video(sha256=SHA, path="C:/reels/reel.mp4", added_at="t", status="active")
    runs = {
        SHA: [
            _run(Stage.TRANSCRIBE, JobStatus.SUCCEEDED, attempts=1),
            _run(Stage.FRAMES, JobStatus.PENDING, attempts=0),
            _run(Stage.WRITE, JobStatus.FAILED, attempts=3),
        ]
    }
    out = render_status_table([v], runs)
    assert SHA[:12] in out and "reel.mp4" in out
    assert "transcribe" in out and "write" in out and "publish" in out
    assert "OK(1)" in out
    assert "FAIL(3)" in out
    assert ".(0)" in out  # pending stages
    assert "(no videos)" not in out


def test_render_status_table_empty() -> None:
    out = render_status_table([], {})
    assert "(no videos)" in out
