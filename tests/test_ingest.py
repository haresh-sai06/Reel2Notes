from __future__ import annotations

import sqlite3
from pathlib import Path

from reel2notes.config import AppConfig
from reel2notes.db import connect, list_videos
from reel2notes.stages.ingest import ingest_inbox, is_duplicate
from reel2notes.stages.transcribe import sha256_file

EXTS = [".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"]


def test_is_duplicate_pure() -> None:
    known = {"a" * 64}
    assert is_duplicate(known, "a" * 64) is True
    assert is_duplicate(known, "b" * 64) is False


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


def test_ingest_dedup_same_hash_different_filename(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.paths.inbox.mkdir(parents=True)
    payload = b"identical-video-bytes"
    (cfg.paths.inbox / "reel.mp4").write_bytes(payload)
    (cfg.paths.inbox / "same-again.mp4").write_bytes(payload)  # same hash, different name
    (cfg.paths.inbox / "notes.txt").write_text("ignore me", encoding="utf-8")
    (cfg.paths.inbox / "other.mov").write_bytes(b"different")

    conn: sqlite3.Connection = connect(cfg.paths.database)
    first = ingest_inbox(cfg, conn)
    assert first.scanned == 3  # only video files
    assert first.added == 2  # reel.mp4 + other.mov
    assert first.duplicates == 1  # same-again.mp4 duplicate hash
    assert len(list_videos(conn)) == 2

    sha = sha256_file(cfg.paths.inbox / "reel.mp4")
    stored_paths = {v.path for v in list_videos(conn)}
    assert str(cfg.paths.inbox / "reel.mp4") in stored_paths

    # second pass: everything already known -> no new inserts
    second = ingest_inbox(cfg, conn)
    assert second.added == 0 and second.duplicates == 3
    assert len(list_videos(conn)) == 2

    # re-check hash keying
    assert any(v.sha256 == sha for v in list_videos(conn))
