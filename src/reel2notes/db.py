from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from reel2notes.models.job import (
    STAGE_ORDER,
    InvalidTransition,
    JobStatus,
    Stage,
    StageRun,
    Video,
    can_transition,
    stages_after,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    sha256   TEXT PRIMARY KEY,
    path     TEXT NOT NULL,
    added_at TEXT NOT NULL,
    status   TEXT NOT NULL DEFAULT 'ingested',
    error    TEXT
);
CREATE TABLE IF NOT EXISTS stage_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256      TEXT NOT NULL REFERENCES videos(sha256),
    stage       TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    started_at  TEXT,
    finished_at TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    logs        TEXT,
    UNIQUE (sha256, stage)
);
CREATE INDEX IF NOT EXISTS idx_stage_runs_stage_status ON stage_runs (stage, status);
CREATE INDEX IF NOT EXISTS idx_stage_runs_sha256 ON stage_runs (sha256);
"""

# Legacy Phase-1 table name (migrated into videos + stage_runs if present).
_LEGACY_JOBS = "jobs"


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(database: Path) -> sqlite3.Connection:
    """Open (creating if needed) SQLite, apply schema, migrate legacy Phase-1 state."""
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(database))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA)
    conn.commit()
    _ensure_caption_column(conn)
    _ensure_logs_column(conn)
    _migrate_legacy_jobs(conn)
    return conn


def _ensure_caption_column(conn: sqlite3.Connection) -> None:
    """Additive migration: add videos.caption if missing."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(videos)")}
    if "caption" not in cols:
        conn.execute("ALTER TABLE videos ADD COLUMN caption TEXT NOT NULL DEFAULT ''")
        conn.commit()


def _ensure_logs_column(conn: sqlite3.Connection) -> None:
    """Additive migration: add stage_runs.logs if missing."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(stage_runs)")}
    if "logs" not in cols:
        conn.execute("ALTER TABLE stage_runs ADD COLUMN logs TEXT")
        conn.commit()


def _migrate_legacy_jobs(conn: sqlite3.Connection) -> None:
    """One-time migration from Phase-1 `jobs(sha256, source_file, stage, status, ...)`."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if _LEGACY_JOBS not in tables:
        return
    try:
        rows = list(
            conn.execute(
                "SELECT sha256, source_file, stage, status, error, output_path, created_at, "
                f"updated_at FROM {_LEGACY_JOBS}"
            )
        )
    except sqlite3.DatabaseError:
        rows = []
    for row in rows:
        sha256 = row["sha256"]
        if not isinstance(sha256, str) or len(sha256) != 64:
            continue
        if get_video(conn, sha256) is None:
            conn.execute(
                "INSERT INTO videos (sha256, path, added_at, status, error) VALUES (?, ?, ?, ?, ?)",
                (
                    sha256,
                    row["source_file"] or "",
                    row["created_at"] or _utcnow(),
                    "ingested",
                    row["error"],
                ),
            )
            _ensure_stage_rows(conn, sha256)
        stage_name = row["stage"]
        if stage_name in {s.value for s in STAGE_ORDER}:
            status = row["status"]
            mapped = (
                JobStatus(status)
                if status in {s.value for s in JobStatus}
                else JobStatus.PENDING
            )
            conn.execute(
                """
                UPDATE stage_runs SET status = ?, error = ?, finished_at = ?
                WHERE sha256 = ? AND stage = ?
                """,
                (
                    str(mapped),
                    row["error"],
                    row["updated_at"] if mapped in {JobStatus.SUCCEEDED, JobStatus.FAILED} else None,
                    sha256,
                    stage_name,
                ),
            )
    conn.commit()
    conn.execute(f"ALTER TABLE {_LEGACY_JOBS} RENAME TO {_LEGACY_JOBS}_legacy")
    conn.commit()


def _ensure_stage_rows(conn: sqlite3.Connection, sha256: str) -> None:
    for stage in STAGE_ORDER:
        conn.execute(
            """
            INSERT INTO stage_runs (sha256, stage, status, attempts)
            VALUES (?, ?, ?, 0)
            ON CONFLICT (sha256, stage) DO NOTHING
            """,
            (sha256, str(stage), str(JobStatus.PENDING)),
        )


def add_video(
    conn: sqlite3.Connection, sha256: str, path: str, added_at: str | None = None, caption: str = ""
) -> bool:
    """Insert a video if its hash is new. Returns True if inserted, False if duplicate."""
    if video_exists(conn, sha256):
        return False  # duplicate hash (even with a different filename): ignore
    conn.execute(
        "INSERT INTO videos (sha256, path, added_at, status, caption) VALUES (?, ?, ?, 'ingested', ?)",
        (sha256, path, added_at or _utcnow(), caption),
    )
    _ensure_stage_rows(conn, sha256)
    conn.commit()
    return True


def video_exists(conn: sqlite3.Connection, sha256: str) -> bool:
    cur = conn.execute("SELECT 1 FROM videos WHERE sha256 = ?", (sha256,))
    return cur.fetchone() is not None


def get_video(conn: sqlite3.Connection, sha256: str) -> Video | None:
    row = conn.execute("SELECT * FROM videos WHERE sha256 = ?", (sha256,)).fetchone()
    return _row_to_video(row) if row is not None else None


def list_videos(conn: sqlite3.Connection) -> list[Video]:
    return [_row_to_video(r) for r in conn.execute("SELECT * FROM videos ORDER BY added_at, sha256")]


def _row_to_video(row: sqlite3.Row) -> Video:
    keys = row.keys()
    return Video(
        sha256=row["sha256"],
        path=row["path"],
        added_at=row["added_at"],
        status=row["status"],
        error=row["error"],
        caption=row["caption"] if "caption" in keys else "",
    )


def get_stage_run(conn: sqlite3.Connection, sha256: str, stage: Stage) -> StageRun | None:
    row = conn.execute(
        "SELECT * FROM stage_runs WHERE sha256 = ? AND stage = ?", (sha256, str(stage))
    ).fetchone()
    return _row_to_stage_run(row) if row is not None else None


def list_stage_runs(conn: sqlite3.Connection, sha256: str) -> list[StageRun]:
    rows = conn.execute(
        "SELECT * FROM stage_runs WHERE sha256 = ? ORDER BY id", (sha256,)
    ).fetchall()
    return [_row_to_stage_run(r) for r in rows]


def _row_to_stage_run(row: sqlite3.Row) -> StageRun:
    return StageRun(
        id=row["id"],
        sha256=row["sha256"],
        stage=Stage(row["stage"]),
        status=JobStatus(row["status"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        attempts=row["attempts"],
        error=row["error"],
        logs=row["logs"],
    )


def select_runnable(
    conn: sqlite3.Connection,
    stage: Stage,
    requires: tuple[Stage, ...] | Stage | None,
    max_attempts: int,
    only_sha256: str | None = None,
) -> list[Video]:
    """Videos whose required prerequisite stages are all succeeded and current
    stage is pending/failed with attempts < max_attempts. Ordered by added_at, sha256.
    `only_sha256` narrows the batch to a single video (per-reel run)."""
    if requires is None:
        reqs: tuple[Stage, ...] = ()
    elif isinstance(requires, Stage):
        reqs = (requires,)
    else:
        reqs = tuple(requires)

    # Build clause text and parameters together: the JOIN placeholders come
    # before the WHERE ones, so appending `only_sha256` separately would land
    # it after the prerequisite statuses and silently match nothing.
    clauses = ["cur.status IN (?, ?)", "cur.attempts < ?"]
    where_params: list[object] = [str(JobStatus.PENDING), str(JobStatus.FAILED), max_attempts]
    if only_sha256 is not None:
        clauses.append("v.sha256 = ?")
        where_params.append(only_sha256)
    joins: list[str] = []
    join_params: list[object] = []
    for i, req in enumerate(reqs):
        alias = f"req{i}"
        joins.append(
            f"JOIN stage_runs {alias} ON {alias}.sha256 = v.sha256 AND {alias}.stage = ?"
        )
        join_params.append(str(req))
        clauses.append(f"{alias}.status = ?")
        where_params.append(str(JobStatus.SUCCEEDED))
    sql = (
        "SELECT v.* FROM videos v "
        "JOIN stage_runs cur ON cur.sha256 = v.sha256 AND cur.stage = ? "
        + " ".join(joins)
        + " WHERE "
        + " AND ".join(clauses)
        + " ORDER BY v.added_at, v.sha256"
    )
    params: list[object] = [str(stage)] + join_params + where_params
    return [_row_to_video(r) for r in conn.execute(sql, params).fetchall()]


def mark_running(conn: sqlite3.Connection, sha256: str, stage: Stage) -> StageRun:
    run = _require_run(conn, sha256, stage)
    _check_transition(run, JobStatus.RUNNING)
    now = _utcnow()
    conn.execute(
        """
        UPDATE stage_runs
        SET status = ?, started_at = ?, finished_at = NULL, attempts = attempts + 1, error = NULL
        WHERE sha256 = ? AND stage = ?
        """,
        (str(JobStatus.RUNNING), now, sha256, str(stage)),
    )
    conn.commit()
    return _require_run(conn, sha256, stage)


def mark_succeeded(conn: sqlite3.Connection, sha256: str, stage: Stage, logs: str | None = None) -> StageRun:
    run = _require_run(conn, sha256, stage)
    _check_transition(run, JobStatus.SUCCEEDED)
    now = _utcnow()
    conn.execute(
        "UPDATE stage_runs SET status = ?, finished_at = ?, error = NULL, logs = ? WHERE sha256 = ? AND stage = ?",
        (str(JobStatus.SUCCEEDED), now, logs, sha256, str(stage)),
    )
    conn.execute(
        "UPDATE videos SET error = NULL WHERE sha256 = ?", (sha256,)
    )
    _refresh_video_status(conn, sha256)
    conn.commit()
    return _require_run(conn, sha256, stage)


def mark_failed(conn: sqlite3.Connection, sha256: str, stage: Stage, error: str, logs: str | None = None) -> StageRun:
    run = _require_run(conn, sha256, stage)
    _check_transition(run, JobStatus.FAILED)
    now = _utcnow()
    conn.execute(
        "UPDATE stage_runs SET status = ?, finished_at = ?, error = ?, logs = ? WHERE sha256 = ? AND stage = ?",
        (str(JobStatus.FAILED), now, error, logs, sha256, str(stage)),
    )
    conn.execute("UPDATE videos SET status = 'failed', error = ? WHERE sha256 = ?", (error, sha256))
    conn.commit()
    return _require_run(conn, sha256, stage)


def _refresh_video_status(conn: sqlite3.Connection, sha256: str) -> None:
    last = STAGE_ORDER[-1]
    run = get_stage_run(conn, sha256, last)
    status = "done" if run is not None and run.status == JobStatus.SUCCEEDED else "active"
    conn.execute("UPDATE videos SET status = ? WHERE sha256 = ? AND status != 'failed'", (status, sha256))


def reset_stale_running(conn: sqlite3.Connection) -> int:
    """Reset stage_runs left in RUNNING (crash) to PENDING. Returns count."""
    cur = conn.execute(
        "UPDATE stage_runs SET status = ? WHERE status = ?",
        (str(JobStatus.PENDING), str(JobStatus.RUNNING)),
    )
    conn.commit()
    return cur.rowcount


def reset_video(conn: sqlite3.Connection, sha256: str) -> int:
    """`retry <sha>`: reset every failed stage for this video to pending, attempts=0."""
    cur = conn.execute(
        """
        UPDATE stage_runs
        SET status = ?, attempts = 0, error = NULL, started_at = NULL, finished_at = NULL
        WHERE sha256 = ? AND status = ?
        """,
        (str(JobStatus.PENDING), sha256, str(JobStatus.FAILED)),
    )
    conn.execute("UPDATE videos SET status = 'active', error = NULL WHERE sha256 = ?", (sha256,))
    conn.commit()
    return cur.rowcount


def requeue_stage(conn: sqlite3.Connection, stage: Stage) -> int:
    """`requeue --stage X`: reset stage X and all downstream stages to pending, attempts=0."""
    targets = [stage, *stages_after(stage)]
    placeholders = ",".join("?" for _ in targets)
    cur = conn.execute(
        f"""
        UPDATE stage_runs
        SET status = ?, attempts = 0, error = NULL, started_at = NULL, finished_at = NULL
        WHERE stage IN ({placeholders})
        """,
        (str(JobStatus.PENDING), *[str(s) for s in targets]),
    )
    conn.commit()
    return cur.rowcount


def reset_to_pending(conn: sqlite3.Connection, sha256: str, stage: Stage) -> None:
    """Recovery: force one stage back to pending regardless of status (cache lost)."""
    conn.execute(
        """
        UPDATE stage_runs
        SET status = ?, attempts = 0, error = NULL, started_at = NULL, finished_at = NULL
        WHERE sha256 = ? AND stage = ?
        """,
        (str(JobStatus.PENDING), sha256, str(stage)),
    )
    conn.commit()


def _require_run(conn: sqlite3.Connection, sha256: str, stage: Stage) -> StageRun:
    run = get_stage_run(conn, sha256, stage)
    if run is None:
        raise InvalidTransition(f"no stage_runs row for sha256={sha256} stage={stage}")
    return run


def _check_transition(run: StageRun, target: JobStatus) -> None:
    if not can_transition(run.status, target):
        raise InvalidTransition(
            f"cannot transition {run.status} -> {target} for sha256={run.sha256} stage={run.stage}"
        )
