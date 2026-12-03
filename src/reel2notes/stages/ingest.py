from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from reel2notes.config import AppConfig
from reel2notes.db import add_video
from reel2notes.stages.transcribe import discover_videos, sha256_file


@dataclass
class IngestResult:
    scanned: int = 0
    added: int = 0
    duplicates: int = 0
    added_sha256: list[str] | None = None


def is_duplicate(existing_hashes: set[str], sha256: str) -> bool:
    """Dedup decision: same hash already known (regardless of filename). Pure logic."""
    return sha256 in existing_hashes


def ingest_inbox(cfg: AppConfig, conn: sqlite3.Connection, logger: object | None = None) -> IngestResult:
    """Scan inbox for video files; hash; insert new; ignore duplicate hashes."""
    result = IngestResult(added_sha256=[])
    info = getattr(logger, "info", None)
    videos = discover_videos(cfg.paths.inbox, cfg.video_extensions)
    known = {r[0] for r in conn.execute("SELECT sha256 FROM videos")}
    for video in videos:
        result.scanned += 1
        sha256 = sha256_file(video)
        if is_duplicate(known, sha256):
            result.duplicates += 1
            continue
        inserted = add_video(conn, sha256, str(video))
        if inserted:
            known.add(sha256)
            result.added += 1
            assert result.added_sha256 is not None
            result.added_sha256.append(sha256)
            if callable(info):
                info("video_ingested", sha256=sha256, path=str(video))
    return result
