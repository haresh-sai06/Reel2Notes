from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect
from reel2notes.stages.worker import GpuLock, has_work, run_worker


def test_gpu_lock_exclusive(tmp_path: Path) -> None:
    lock_path = tmp_path / ".gpu.lock"
    a = GpuLock(lock_path)
    b = GpuLock(lock_path)
    assert a.acquire() is True
    assert b.acquire() is False  # held
    assert lock_path.exists()
    a.release()
    assert not lock_path.exists()
    assert b.acquire() is True
    b.release()


def test_gpu_lock_releases_on_exception(tmp_path: Path) -> None:
    lock_path = tmp_path / ".gpu.lock"
    with pytest.raises(RuntimeError):
        with GpuLock(lock_path):
            raise RuntimeError("boom")
    assert not lock_path.exists()


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "inbox"), "cache": str(tmp_path / "cache"),
                      "vault": str(tmp_path / "vault"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
        }
    )


def test_has_work_pending(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    conn: sqlite3.Connection = connect(cfg.paths.database)
    assert has_work(conn, 3) is False
    add_video(conn, "a" * 64, "x.mp4")  # transcribe pending; transcribe registered
    assert has_work(conn, 3) is True


def test_run_worker_once_idle_and_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    cfg.paths.inbox.mkdir(parents=True)
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    import reel2notes.stages.worker as w

    # idle: no work -> no run_all
    called = {"n": 0}
    monkeypatch.setattr(w, "run_all", lambda *a, **k: called.__setitem__("n", called["n"] + 1))
    rc = run_worker(cfg, logger, interval_seconds=0.0, once=True)
    assert rc == 0 and called["n"] == 0

    # new job in inbox -> run_all under GPU lock, then idle
    (cfg.paths.inbox / "reel.mp4").write_bytes(b"video")
    rc = run_worker(cfg, logger, interval_seconds=0.0, once=True)
    assert rc == 0 and called["n"] == 1
    assert not (cfg.paths.cache / ".gpu.lock").exists()  # released
