from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path

import structlog

from reel2notes.config import AppConfig, load_config
from reel2notes.db import (
    connect,
    list_stage_runs,
    list_videos,
    requeue_stage,
    reset_stale_running,
    reset_video,
)
from reel2notes.models.job import STAGE_ORDER, Stage, StageRun, Video
from reel2notes.stages.common import free_gpu_memory
from reel2notes.stages.contact_sheet import write_contact_sheet
from reel2notes.stages.frames import FramesProcessor  # noqa: F401 - registers processor
from reel2notes.stages.ingest import ingest_inbox
from reel2notes.stages.ocr import OcrProcessor  # noqa: F401 - registers processor
from reel2notes.stages.publish import PublishProcessor  # noqa: F401 - registers processor
from reel2notes.stages.pipeline import run_all, run_stage
from reel2notes.stages.resolve import ResolveProcessor  # noqa: F401 - registers processor
from reel2notes.stages.transcribe import TranscribeProcessor  # noqa: F401 - registers processor
from reel2notes.stages.understand import UnderstandProcessor  # noqa: F401 - registers processor
from reel2notes.stages.verify import VerifyProcessor  # noqa: F401 - registers processor
from reel2notes.stages.write import WriteProcessor  # noqa: F401 - registers processor

logger = structlog.get_logger("reel2notes")


def configure_logging(level: int = logging.INFO) -> None:
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def render_status_table(videos: list[Video], runs_by_sha: dict[str, list[StageRun]]) -> str:
    """Render `status` output: a table of videos by stage. Pure logic."""
    short_stages = [s.value for s in STAGE_ORDER]
    header = ["sha256", "path", *short_stages]
    rows: list[list[str]] = []
    for v in videos:
        runs = {r.stage: r for r in runs_by_sha.get(v.sha256, [])}
        cells = [v.sha256[:12], Path(v.path).name]
        for stage in STAGE_ORDER:
            run = runs.get(stage)
            if run is None:
                cells.append("-")
            else:
                mark = {
                    "pending": ".",
                    "running": ">",
                    "succeeded": "OK",
                    "failed": "FAIL",
                }.get(run.status.value, run.status.value)
                cells.append(f"{mark}({run.attempts})")
        rows.append(cells)
    widths = [len(h) for h in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(header))]
    lines.append("  ".join("-" * widths[i] for i in range(len(header))))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    if not videos:
        lines.append("(no videos)")
    lines.append("")
    lines.append("cells: OK=succeeded  FAIL=failed  .=pending  >=running  -=n/a   (attempts)")
    return "\n".join(lines)


def _print_status(conn: sqlite3.Connection) -> None:
    videos = list_videos(conn)
    runs_by_sha = {v.sha256: list_stage_runs(conn, v.sha256) for v in videos}
    print(render_status_table(videos, runs_by_sha))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="reel2notes", description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path("config.yaml"), help="Path to config.yaml"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Ingest inbox + run stage(s); batched stage-by-stage")
    # `--stage <name>`; `--stage all` (Phase-1 compatible) or `--all` runs every registered stage in order
    run.add_argument(
        "--stage", choices=[s.value for s in Stage] + ["all"], help="single stage name or 'all'"
    )
    run.add_argument("--all", action="store_true", help="run every registered stage in order")
    run.add_argument(
        "--compare",
        action="store_true",
        help="stage=understand: run text-only AND with-frames per reel, print a diff",
    )

    sub.add_parser("status", help="table of videos by stage")

    retry = sub.add_parser("retry", help="reset failed stages for a video to pending")
    retry.add_argument("sha", help="video sha256 (full or unique prefix)")

    requeue = sub.add_parser("requeue", help="reset a stage + downstream stages to pending")
    requeue.add_argument("--stage", required=True, choices=[s.value for s in Stage])

    sub.add_parser("watch", help="poll inbox every watch_interval_seconds, ingest new reels")
    sub.add_parser("ingest", help="scan inbox once, insert new videos")

    debug = sub.add_parser("debug", help="debugging utilities")
    debug_sub = debug.add_subparsers(dest="debug_command", required=True)
    sheet = debug_sub.add_parser("contact-sheet", help="write HTML contact sheet (frame + OCR)")
    sheet.add_argument("sha", help="video sha256 (full or unique prefix)")
    sheet.add_argument("--output", type=Path, default=None, help="output HTML path")

    anki = sub.add_parser("export-anki", help="build one Anki deck per concept (.apkg) via genanki")
    anki.add_argument("--output", type=Path, default=Path("data/reel2notes.apkg"))

    serve = sub.add_parser("serve", help="run local FastAPI service + web UI (127.0.0.1 only)")
    serve.add_argument("--port", type=int, default=8000)

    eval_gold = sub.add_parser("eval-gold", help="regression: run gold set, report hit-rate/OCR-sim/grounding/sec")
    eval_gold.add_argument("--gold-dir", type=Path, default=Path("evals/gold"))
    eval_gold.add_argument("--work-dir", type=Path, default=Path("data/eval-work"))
    eval_gold.add_argument("--output", type=Path, default=None)

    cmp = sub.add_parser("eval-compare", help="config comparison over the gold set")
    cmp.add_argument("--gold-dir", type=Path, default=Path("evals/gold"))
    cmp.add_argument("--work-dir", type=Path, default=Path("data/eval-compare"))
    cmp.add_argument("--set", dest="sets", action="append", default=[], help="name=key=value (repeatable) or preset name")
    cmp.add_argument("--output", type=Path, default=None)

    retain = sub.add_parser("retain", help="retention job + disk usage report")
    retain.add_argument("--dry-run", action="store_true")

    worker = sub.add_parser("worker", help="batch worker: new jobs -> run all stages in order, then idle")
    worker.add_argument("--interval", type=float, default=30.0)
    worker.add_argument("--once", action="store_true", help="single pass, no loop")
    return parser


def _resolve_stage_arg(args: argparse.Namespace) -> str | None:
    """Accept `--stage X`, `--all`, and Phase-1 `--stage all`."""
    if getattr(args, "all", False):
        return "all"
    stage = args.stage
    if stage == "all":
        return "all"
    return stage


def _find_sha(conn: sqlite3.Connection, sha_or_prefix: str) -> str:
    row = conn.execute("SELECT sha256 FROM videos WHERE sha256 = ?", (sha_or_prefix,)).fetchone()
    if row is not None:
        return row[0]
    rows = conn.execute(
        "SELECT sha256 FROM videos WHERE sha256 LIKE ?", (sha_or_prefix + "%",)
    ).fetchall()
    if len(rows) == 1:
        return rows[0][0]
    if not rows:
        raise SystemExit(f"no video with sha256 matching {sha_or_prefix!r}")
    raise SystemExit(f"ambiguous sha256 prefix {sha_or_prefix!r} ({len(rows)} matches)")


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = _build_parser()
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    for directory in (cfg.paths.inbox, cfg.paths.cache, cfg.paths.vault):
        directory.mkdir(parents=True, exist_ok=True)
    cfg.paths.database.parent.mkdir(parents=True, exist_ok=True)

    if args.command == "serve":
        from reel2notes.api import main_serve

        main_serve(args.config, port=args.port)  # manages its own connections
        return 0

    if args.command == "eval-gold":
        from reel2notes.evals import load_gold_set, run_eval

        cases = load_gold_set(args.gold_dir)
        report = run_eval(cfg, cases, logger, args.work_dir, args.gold_dir / "reels")
        text = report.render("gold-set eval")
        print(text)
        if args.output:
            args.output.write_text(text, encoding="utf-8")
        return 0

    if args.command == "eval-compare":
        from reel2notes.evals import CONFIG_PRESETS, load_gold_set, parse_value, run_config_comparison

        cases = load_gold_set(args.gold_dir)
        variants: dict[str, list[tuple[str, object]]] = {}
        for spec in args.sets:
            if spec in CONFIG_PRESETS:
                variants[spec] = list(CONFIG_PRESETS[spec])
                continue
            name, _, kv = spec.partition("=")
            key, _, val = kv.partition("=")
            variants.setdefault(name, []).append((key, parse_value(val)))
        if not variants:
            variants = {k: list(v) for k, v in CONFIG_PRESETS.items()}
        text = run_config_comparison(cfg, cases, logger, args.work_dir, args.gold_dir / "reels", variants)
        print(text)
        if args.output:
            args.output.write_text(text, encoding="utf-8")
        return 0

    if args.command == "worker":
        from reel2notes.stages.worker import run_worker

        for directory in (cfg.paths.inbox, cfg.paths.cache, cfg.paths.vault):
            directory.mkdir(parents=True, exist_ok=True)
        return run_worker(cfg, logger, interval_seconds=args.interval, once=args.once)

    conn = connect(cfg.paths.database)
    try:
        reset_count = reset_stale_running(conn)
        if reset_count:
            logger.info("reset_stale_running", count=reset_count)
        return _dispatch(args, cfg, conn, parser)
    finally:
        conn.close()


def _dispatch(
    args: argparse.Namespace, cfg: AppConfig, conn: sqlite3.Connection, parser: argparse.ArgumentParser
) -> int:
    if args.command == "retain":
        from reel2notes.stages.retention import run_retention

        report = run_retention(cfg, conn, logger, dry_run=args.dry_run)
        print(report.render())
        return 0

    if args.command == "status":
        _print_status(conn)
        return 0

    if args.command == "ingest":
        result = ingest_inbox(cfg, conn, logger)
        logger.info("ingest_finished", **result.__dict__)
        return 0

    if args.command == "retry":
        sha = _find_sha(conn, args.sha)
        reset_count = reset_video(conn, sha)
        logger.info("retry", sha256=sha, reset_failed_stages=reset_count)
        return 0

    if args.command == "requeue":
        stage = Stage(args.stage)
        count = requeue_stage(conn, stage)
        logger.info("requeue", stage=str(stage), reset_rows=count)
        return 0

    if args.command == "watch":
        return _watch(cfg, conn)

    if args.command == "export-anki":
        from reel2notes.stages.anki import export_anki

        path = export_anki(cfg.paths.vault, cfg.paths.cache, args.output)
        print(str(path))
        return 0

    if args.command == "debug":
        if args.debug_command == "contact-sheet":
            sha = _find_sha(conn, args.sha)
            cache_dir = cfg.paths.cache / sha
            output = args.output or (cache_dir / "contact_sheet.html")
            path = write_contact_sheet(sha, cache_dir, output)
            print(str(path))
            return 0
        raise SystemExit(f"unknown debug command {args.debug_command!r}")

    if args.command == "run":
        # ingest manual drops first (no scraping/downloading)
        ingest = ingest_inbox(cfg, conn, logger)
        logger.info("ingest_finished", added=ingest.added, duplicates=ingest.duplicates)

        selection = _resolve_stage_arg(args)

        if getattr(args, "compare", False) and selection == str(Stage.UNDERSTAND):
            return _compare_understand(cfg, conn)
        results = []
        if selection == "all":
            results = run_all(cfg, conn, logger)
            free_gpu_memory(logger)
        elif selection is None:
            parser.error("run requires --stage <name>, --stage all, or --all")
        else:
            results = [run_stage(Stage(selection), cfg, conn, logger)]
            free_gpu_memory(logger)

        failed_total = sum(r.failed for r in results)
        for r in results:
            logger.info("stage_result", **r.model_dump())
        if failed_total:
            logger.error("run_finished_with_failures", failed=failed_total)
            return 1
        logger.info("run_finished_ok")
        return 0

    raise SystemExit(f"unknown command {args.command!r}")


def _compare_understand(cfg: AppConfig, conn: sqlite3.Connection) -> int:
    """`--compare`: run text-only and with-frames per reel; print diff; don't mutate state."""
    import gc

    from reel2notes.stages.pipeline import StageContext, requires_of, active_order
    from reel2notes.stages.understand import UnderstandProcessor, diff_understanding, run_compare_for_video
    from reel2notes.db import select_runnable

    proc = UnderstandProcessor()
    requires = requires_of(Stage.UNDERSTAND, active_order())
    max_attempts = cfg.stages.max_attempts
    videos = select_runnable(conn, Stage.UNDERSTAND, requires, max_attempts)
    if not videos:
        # compare is diagnostic: include already-succeeded videos whose inputs exist
        rows = conn.execute("SELECT * FROM videos ORDER BY added_at, sha256").fetchall()
        from reel2notes.models.job import Video

        videos = [
            Video(sha256=r["sha256"], path=r["path"], added_at=r["added_at"], status=r["status"], error=r["error"])
            for r in rows
            if (cfg.paths.cache / r["sha256"] / "ocr.json").exists()
            and (cfg.paths.cache / r["sha256"] / "transcript.json").exists()
        ]
    if not videos:
        print("(no reels with transcript + ocr + frames to compare)")
        return 0

    ctx = StageContext(cfg=cfg, conn=conn, logger=logger)
    proc.setup(ctx)
    try:
        for video in videos:
            print("=" * 78)
            print(f"REEL {video.sha256[:12]}  {video.path}")
            print("=" * 78)
            text_only, with_frames = run_compare_for_video(ctx, video)
            diff = diff_understanding(
                text_only, with_frames, label_a="text-only", label_b="with-frames"
            )
            print(diff if diff.strip() else "(no differences)")
    finally:
        proc.teardown(ctx)
        gc.collect()
    return 0


def _watch(cfg: AppConfig, conn: sqlite3.Connection) -> int:
    import time

    interval = cfg.stages.watch_interval_seconds
    logger.info("watch_started", inbox=str(cfg.paths.inbox), interval_seconds=interval)
    try:
        while True:
            result = ingest_inbox(cfg, conn, logger)
            logger.info(
                "watch_tick", scanned=result.scanned, added=result.added, duplicates=result.duplicates
            )
            time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("watch_stopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
