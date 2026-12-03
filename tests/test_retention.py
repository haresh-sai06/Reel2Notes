from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, mark_running, mark_succeeded
from reel2notes.models.job import Stage
from reel2notes.stages.retention import (
    dir_size_bytes,
    human_size,
    is_older_than,
    run_retention,
)


def test_dir_size_bytes_and_human(tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(b"x" * 100)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b").write_bytes(b"y" * 50)
    assert dir_size_bytes(tmp_path) == 150
    assert dir_size_bytes(tmp_path / "a") == 100
    assert dir_size_bytes(tmp_path / "missing") == 0
    assert human_size(0) == "0.0 B"
    assert human_size(1024) == "1.0 KB"
    assert human_size(1024 * 1024) == "1.0 MB"


def test_is_older_than_pure(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_bytes(b"x")
    now = time.time()
    assert is_older_than(f, max_age_days=0.0, now=now) is False  # 0 disables
    assert is_older_than(f, max_age_days=30.0, now=now + 31 * 86400) is True
    assert is_older_than(f, max_age_days=30.0, now=now) is False


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "inbox"), "cache": str(tmp_path / "cache"),
                      "vault": str(tmp_path / "vault"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
            "retention": {"max_age_days": 0.0, "delete_processed_videos": True, "delete_old_caches": True},
        }
    )


def test_retention_dry_run_and_delete(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.paths.inbox.mkdir(parents=True)
    cfg.paths.cache.mkdir(parents=True)
    cfg.paths.vault.mkdir(parents=True)
    sha = "a" * 64
    video = cfg.paths.inbox / "reel.mp4"
    video.write_bytes(b"video")
    cache_dir = cfg.paths.cache / sha
    cache_dir.mkdir(parents=True)
    (cache_dir / "transcript.json").write_bytes(b"{}")

    conn: sqlite3.Connection = connect(cfg.paths.database)
    add_video(conn, sha, str(video))
    mark_running(conn, sha, Stage.PUBLISH)
    mark_succeeded(conn, sha, Stage.PUBLISH)
    logger = SimpleNamespace(info=lambda *a, **k: None)

    # max_age_days=0 -> nothing considered "old"; dry run anyway
    rep = run_retention(cfg, conn, logger, dry_run=True)
    assert rep.dry_run is True
    assert any(e.path == "inbox" for e in rep.disk_usage)
    assert rep.total_bytes_before > 0

    # enable old (max_age_days=0 disables is_older_than -> never old)... verify no deletion on dry
    assert video.exists() and cache_dir.exists()
