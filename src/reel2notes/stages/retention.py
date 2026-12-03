from __future__ import annotations

import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from reel2notes.config import AppConfig
from reel2notes.models.job import JobStatus, Stage

# ---------- pure logic ----------

def dir_size_bytes(path: Path) -> int:
    """Total size in bytes of a file or directory tree. Pure (reads fs)."""
    path = Path(path)
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                continue
    return total


def human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def is_older_than(path: Path, max_age_days: float, now: float | None = None) -> bool:
    """True if mtime older than `max_age_days`. Pure-ish."""
    if max_age_days <= 0:
        return False
    now = time.time() if now is None else now
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return False
    return (now - mtime) >= max_age_days * 86400.0


@dataclass
class RetentionPolicy:
    max_age_days: float = 30.0
    delete_processed_videos: bool = True
    delete_old_caches: bool = True


@dataclass
class DiskEntry:
    path: str
    bytes: int
    human: str


@dataclass
class RetentionReport:
    dry_run: bool
    deleted_videos: list[str] = field(default_factory=list)
    deleted_caches: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    disk_usage: list[DiskEntry] = field(default_factory=list)
    total_bytes_before: int = 0
    total_bytes_after: int = 0

    def render(self) -> str:
        lines = ["# retention", f"dry_run={self.dry_run}", ""]
        lines.append(f"deleted processed videos: {len(self.deleted_videos)}")
        for v in self.deleted_videos:
            lines.append(f"  - {v}")
        lines.append(f"deleted old caches: {len(self.deleted_caches)}")
        for c in self.deleted_caches:
            lines.append(f"  - {c}")
        if self.skipped:
            lines.append("skipped: " + ", ".join(self.skipped[:10]))
        lines += ["", "## disk usage"]
        for e in self.disk_usage:
            lines.append(f"  {e.human:>10}  {e.path}")
        lines.append(f"\ntotal before: {human_size(self.total_bytes_before)}")
        lines.append(f"total after:  {human_size(self.total_bytes_after)}")
        if self.dry_run:
            lines.append("\n(dry run; nothing deleted)")
        return "\n".join(lines)


# ---------- retention job ----------

def _retention_cfg(cfg: AppConfig) -> RetentionPolicy:
    r = cfg.retention
    return RetentionPolicy(max_age_days=r.max_age_days, delete_processed_videos=r.delete_processed_videos, delete_old_caches=r.delete_old_caches)


def _processed_videos(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """(sha256, source_path) for videos whose `publish` stage succeeded."""
    rows = conn.execute(
        """
        SELECT v.sha256, v.path FROM videos v
        JOIN stage_runs s ON s.sha256 = v.sha256 AND s.stage = ?
        WHERE s.status = ?
        """,
        (str(Stage.PUBLISH), str(JobStatus.SUCCEEDED)),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def run_retention(cfg: AppConfig, conn: sqlite3.Connection, logger: object, *, dry_run: bool = False) -> RetentionReport:
    """Delete processed videos + old caches per policy; print disk usage. Non-destructive if dry_run."""
    rcfg = _retention_cfg(cfg)
    effective_dry = dry_run
    report = RetentionReport(dry_run=dry_run)

    inbox = cfg.paths.inbox
    cache = cfg.paths.cache
    vault = cfg.paths.vault

    # snapshot sizes before
    roots = [inbox, cache, vault, cfg.paths.database]
    report.total_bytes_before = sum(dir_size_bytes(p) for p in roots)

    # ---- delete processed videos ----
    if rcfg.delete_processed_videos:
        for sha, source_path in _processed_videos(conn):
            src = Path(source_path)
            if not src.exists():
                continue
            if not is_older_than(src, rcfg.max_age_days):
                report.skipped.append(f"video {src.name} (too recent)")
                continue
            report.deleted_videos.append(str(src))
            if not effective_dry:
                try:
                    src.unlink()
                except OSError:
                    pass

    # ---- delete old caches ----
    if rcfg.delete_old_caches and cache.exists():
        for sha_dir in cache.iterdir():
            if not sha_dir.is_dir():
                continue
            if not is_older_than(sha_dir, rcfg.max_age_days):
                continue
            report.deleted_caches.append(str(sha_dir))
            if not effective_dry:
                shutil.rmtree(sha_dir, ignore_errors=True)

    # ---- disk usage report ----
    for label, p in (("inbox", inbox), ("cache", cache), ("vault", vault)):
        n = dir_size_bytes(p)
        report.disk_usage.append(DiskEntry(path=label, bytes=n, human=human_size(n)))
    db_size = dir_size_bytes(cfg.paths.database)
    report.disk_usage.append(DiskEntry(path="database", bytes=db_size, human=human_size(db_size)))
    report.total_bytes_after = sum(dir_size_bytes(p) for p in roots)

    info = getattr(logger, "info", None)
    if callable(info):
        info("retention", dry_run=dry_run, deleted_videos=len(report.deleted_videos),
             deleted_caches=len(report.deleted_caches), total_after=report.total_bytes_after)
    return report


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
