from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from reel2notes.config import AppConfig, load_config
from reel2notes.db import (
    connect,
    get_video,
    list_stage_runs,
    list_videos,
    reset_stale_running,
    reset_video,
    video_exists,
    add_video,
)
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.models.job import Stage
from reel2notes.stages.common import free_gpu_memory
from reel2notes.stages.concept_index import FlatNumpyIndex
from reel2notes.stages.ingest import ingest_inbox
from reel2notes.stages.pipeline import run_all
from reel2notes.stages.publish import extract_body_without_frontmatter

_WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
_RUN_LOCK = threading.Lock()


def create_app(cfg: AppConfig) -> FastAPI:
    app = FastAPI(title="reel2notes", description="Local-first saved-reel study notes")

    cfg.paths.inbox.mkdir(parents=True, exist_ok=True)
    cfg.paths.cache.mkdir(parents=True, exist_ok=True)
    cfg.paths.vault.mkdir(parents=True, exist_ok=True)
    cfg.paths.database.parent.mkdir(parents=True, exist_ok=True)

    def _conn() -> sqlite3.Connection:
        conn = connect(cfg.paths.database)
        reset_stale_running(conn)
        return conn

    # ---------------- upload ----------------
    @app.post("/upload")
    async def upload(
        files: list[UploadFile] = File(...),
        caption: str = Form(""),
    ) -> dict[str, Any]:
        """Multiple video files + optional caption text. Same SHA-256 check as CLI."""
        conn = _conn()
        added: list[str] = []
        duplicates: list[str] = []
        try:
            for f in files:
                data = await f.read()
                sha256 = hashlib.sha256(data).hexdigest()
                if video_exists(conn, sha256):
                    duplicates.append(f.filename or sha256)
                    continue  # same hash check; duplicate (even different name) ignored
                safe = _safe_name(f.filename or f"reel_{sha256[:12]}.mp4")
                dest = cfg.paths.inbox / safe
                dest.write_bytes(data)
                if add_video(conn, sha256, str(dest), caption=caption):
                    added.append(sha256)
                else:
                    duplicates.append(f.filename or sha256)
            ingest_inbox(cfg, conn)  # no-op for already-added; catches anything new
        finally:
            conn.close()
        return {"added": added, "duplicates": duplicates, "caption": caption}

    # ---------------- jobs ----------------
    @app.get("/jobs")
    def jobs() -> list[dict[str, Any]]:
        conn = _conn()
        try:
            out = []
            for v in list_videos(conn):
                runs = list_stage_runs(conn, v.sha256)
                out.append({**v.model_dump(), "stages": [r.model_dump() for r in runs]})
            return out
        finally:
            conn.close()

    @app.get("/jobs/{sha}")
    def job(sha: str) -> dict[str, Any]:
        conn = _conn()
        try:
            v = get_video(conn, sha)
            if v is None:
                raise HTTPException(status_code=404, detail="unknown sha256")
            runs = list_stage_runs(conn, sha)
            return {**v.model_dump(), "stages": [r.model_dump() for r in runs]}
        finally:
            conn.close()

    @app.post("/jobs/{sha}/retry")
    def retry(sha: str) -> dict[str, Any]:
        conn = _conn()
        try:
            v = get_video(conn, sha)
            if v is None:
                raise HTTPException(status_code=404, detail="unknown sha256")
            reset_count = reset_video(conn, sha)  # same as CLI `retry <sha>`
            return {"sha256": sha, "reset_failed_stages": reset_count}
        finally:
            conn.close()

    # ---------------- notes ----------------
    @app.get("/notes")
    def notes() -> list[dict[str, Any]]:
        return [_note_summary(p) for p in _note_files(cfg.paths.vault)]

    @app.get("/notes/{slug}")
    def note(slug: str) -> dict[str, Any]:
        for p in _note_files(cfg.paths.vault):
            if p.stem == slug:
                text = p.read_text(encoding="utf-8")
                return {**_note_summary(p), "markdown": text, "body": extract_body_without_frontmatter(text)}
        raise HTTPException(status_code=404, detail="note not found")

    # ---------------- semantic search ----------------
    @app.get("/search")
    def search(q: str, k: int = 5) -> dict[str, Any]:
        """Semantic search over concepts via local embeddings + flat numpy index."""
        if not q.strip():
            raise HTTPException(status_code=400, detail="empty query")
        ocfg = cfg.ollama
        client = OllamaClient(base_url=ocfg.base_url, timeout_seconds=ocfg.request_timeout_seconds)
        index = FlatNumpyIndex(cfg.resolve.concepts_dir)
        try:
            vector = client.embed(ocfg.embedding_model, q, keep_alive=ocfg.keep_alive)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"embedding model unavailable: {exc}") from exc
        finally:
            client.unload(ocfg.embedding_model, keep_alive=ocfg.unload_keep_alive)
            free_gpu_memory(None)
        matches = index.search(vector, k=k, threshold=cfg.resolve.cosine_threshold)
        return {
            "query": q,
            "matches": [
                {"concept": m.canonical_title, "note": m.source_note, "similarity": round(m.similarity, 4)}
                for m in matches
            ],
        }

    # ---------------- run ----------------
    @app.post("/run")
    def run(background: BackgroundTasks) -> dict[str, Any]:
        """Start a full batch in a background worker. Not re-entrant."""
        background.add_task(_run_batch, cfg)
        return {"status": "started", "stage": "all"}

    # ---------------- UI ----------------
    web_dir = _WEB_DIR
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

        @app.get("/", response_class=HTMLResponse)
        def index() -> HTMLResponse:
            return HTMLResponse((web_dir / "index.html").read_text(encoding="utf-8"))

    return app


def _run_batch(cfg: AppConfig) -> None:
    """Background worker: ingest + run all stages, one at a time. No model swapping."""
    from reel2notes.stages.worker import GpuLock, gpu_lock_path

    if not _RUN_LOCK.acquire(blocking=False):
        return  # a batch is already running (in-process)
    gpu_lock = GpuLock(gpu_lock_path(cfg))
    try:
        if not gpu_lock.acquire():
            return  # GPU lock file held by worker/CLI; only one GPU stage at a time
        conn = connect(cfg.paths.database)
        try:
            reset_stale_running(conn)
            ingest_inbox(cfg, conn)
            run_all(cfg, conn, _NullLogger())
        finally:
            conn.close()
    finally:
        free_gpu_memory(None)
        gpu_lock.release()
        _RUN_LOCK.release()


class _NullLogger:
    def info(self, *a: object, **k: object) -> None:
        return None

    def warning(self, *a: object, **k: object) -> None:
        return None

    def error(self, *a: object, **k: object) -> None:
        return None


def _safe_name(name: str) -> str:
    base = Path(name).name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base) or "reel.mp4"


def _note_files(vault: Path) -> list[Path]:
    vault = Path(vault)
    files: list[Path] = []
    concepts = vault / "concepts"
    if concepts.exists():
        files += sorted(concepts.glob("*.md"))
    if vault.exists():
        files += sorted(p for p in vault.glob("*.md") if p.stem not in {"index"})
    seen: set[Path] = set()
    out: list[Path] = []
    for p in files:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _note_summary(p: Path) -> dict[str, Any]:
    import yaml

    text = p.read_text(encoding="utf-8")
    fm: dict[str, Any] = {}
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            fm = yaml.safe_load(parts[1]) or {}
    return {
        "slug": p.stem,
        "title": fm.get("title", p.stem),
        "status": fm.get("status"),
        "grounding_score": fm.get("grounding_score"),
        "tags": fm.get("tags", []),
        "sources": fm.get("sources", []),
        "path": str(p),
    }


def main_serve(cfg_path: Path, host: str = "127.0.0.1", port: int = 8000) -> None:
    """Bind 127.0.0.1 only; no auth (local)."""
    import uvicorn

    cfg = load_config(cfg_path)
    app = create_app(cfg)
    uvicorn.run(app, host="127.0.0.1", port=port)
