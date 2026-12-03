from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from reel2notes.config import AppConfig
from reel2notes.db import connect, reset_stale_running, select_runnable
from reel2notes.models.job import STAGE_ORDER
from reel2notes.stages.common import free_gpu_memory
from reel2notes.stages.ingest import ingest_inbox
from reel2notes.stages.pipeline import PROCESSORS, active_order, requires_of, run_all


class GpuLock:
    """Cross-process advisory lock file. Only one GPU stage at a time.

    Atomic create (O_CREAT|O_EXCL); released in finally. A stale lock left by a
    killed process must be removed manually (or reboot); no silent stealing.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._fd: int | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        os.write(self._fd, str(os.getpid()).encode("ascii"))
        os.close(self._fd)
        self._fd = None
        return True

    def release(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self) -> "GpuLock":
        if not self.acquire():
            raise RuntimeError(f"GPU lock held: {self.path}")
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def gpu_lock_path(cfg: AppConfig) -> Path:
    return cfg.paths.cache / ".gpu.lock"


def has_work(conn: sqlite3.Connection, max_attempts: int) -> bool:
    """Any registered stage runnable for any video? Pure-ish query."""
    order = active_order()
    for stage in order:
        if stage not in PROCESSORS:
            continue
        requires = requires_of(stage, order)
        if select_runnable(conn, stage, requires, max_attempts):
            return True
    return False


def run_worker(
    cfg: AppConfig,
    logger: object,
    *,
    interval_seconds: float = 30.0,
    once: bool = False,
) -> int:
    """Batch worker: when inbox has new jobs, run ALL stages in order, then idle.

    Poll interval; ingest new; GPU lock file; stale reset; one model at a time.
    """
    conn = connect(cfg.paths.database)
    max_attempts = cfg.stages.max_attempts
    lock = GpuLock(gpu_lock_path(cfg))
    info = getattr(logger, "info", None)
    try:
        while True:
            reset_stale_running(conn)
            ingest = ingest_inbox(cfg, conn, logger)
            work = ingest.added > 0 or has_work(conn, max_attempts)

            if work:
                if lock.acquire():
                    try:
                        if callable(info):
                            info("worker_batch_start", added=ingest.added)
                        run_all(cfg, conn, logger)  # all stages in order; no model swapping
                        if callable(info):
                            info("worker_batch_done")
                    finally:
                        lock.release()
                        free_gpu_memory(logger)
                else:
                    if callable(info):
                        info("worker_gpu_locked", lock=str(lock.path))
            elif callable(info):
                info("worker_idle")

            if once:
                return 0
            time.sleep(interval_seconds)
    except KeyboardInterrupt:
        if callable(info):
            info("worker_stopped")
        return 0
    finally:
        conn.close()
