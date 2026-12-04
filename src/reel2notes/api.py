from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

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

_REPO_WEB = Path(__file__).resolve().parent.parent.parent / "web"
_WEB_DIR = _REPO_WEB if _REPO_WEB.exists() else (Path.cwd() / "web")
_RUN_LOCK = threading.Lock()


class UploadUrlRequest(BaseModel):
    url: str = Field(min_length=1)
    caption: str = ""
    cookies_from_browser: str = ""
    auto_run: bool = False


def _download_with_cobalt(url: str, dest_dir: Path, cobalt_url: str) -> Path:
    """Resolve and download media URL via a self-hosted Cobalt instance."""
    endpoint = cobalt_url.rstrip("/") + "/"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps({"url": url}).encode("utf-8"),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    stream_url = payload.get("url")
    if not stream_url:
        raise RuntimeError(f"cobalt returned {payload.get('status')}: {payload.get('error', payload)}")
    filename = _safe_name(payload.get("filename") or f"reel_{hashlib.sha256(url.encode()).hexdigest()[:12]}.mp4")
    if not Path(filename).suffix:
        filename = f"{filename}.mp4"
    dest = dest_dir / filename
    media_req = urllib.request.Request(stream_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(media_req, timeout=120) as mresp, dest.open("wb") as fh:
        shutil.copyfileobj(mresp, fh)
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError("cobalt stream returned empty file")
    return dest


def create_app(cfg: AppConfig) -> FastAPI:
    app = FastAPI(title="reel2notes", description="Local-first saved-reel study notes")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    cfg.paths.inbox.mkdir(parents=True, exist_ok=True)
    cfg.paths.cache.mkdir(parents=True, exist_ok=True)
    cfg.paths.vault.mkdir(parents=True, exist_ok=True)
    cfg.paths.database.parent.mkdir(parents=True, exist_ok=True)

    def _conn() -> sqlite3.Connection:
        return connect(cfg.paths.database)

    # Reset any stale `running` rows from a crashed process once at startup,
    # not on every HTTP poll (which would clobber an active CLI/worker run).
    _startup_conn = _conn()
    try:
        reset_stale_running(_startup_conn)
    finally:
        _startup_conn.close()

    # ---------------- health ----------------
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # ---------------- upload ----------------
    @app.post("/upload")
    async def upload(
        background: BackgroundTasks,
        files: list[UploadFile] = File(...),
        caption: str = Form(""),
        auto_run: bool = Form(False),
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
        if auto_run and added:
            background.add_task(_run_batch, cfg)
        return {"added": added, "duplicates": duplicates, "caption": caption, "auto_started": bool(auto_run and added)}

    @app.post("/upload-url")
    def upload_url(req: UploadUrlRequest, background: BackgroundTasks) -> dict[str, Any]:
        """Download a reel URL via Cobalt (if configured) or yt-dlp into inbox, deduplicated by SHA-256."""
        url = req.url.strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(status_code=400, detail="url must start with http:// or https://")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            downloaded: Path | None = None
            cobalt_err: str | None = None
            cobalt_url = os.environ.get("REEL2NOTES_COBALT_URL", "").strip()
            if cobalt_url and not req.cookies_from_browser.strip():
                try:
                    downloaded = _download_with_cobalt(url, tmp_dir, cobalt_url)
                except Exception as exc:  # noqa: BLE001
                    cobalt_err = str(exc)

            if downloaded is None:
                cmd = [
                    sys.executable, "-m", "yt_dlp",
                    "--no-playlist",
                    "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
                    "--merge-output-format", "mp4",
                    "-o", str(tmp_dir / "%(id)s.%(ext)s"),
                ]
                if req.cookies_from_browser.strip():
                    cmd += ["--cookies-from-browser", req.cookies_from_browser.strip()]
                else:
                    cookies_file = cfg.paths.inbox.parent / "cookies.txt"
                    if cookies_file.exists():
                        cmd += ["--cookies", str(cookies_file)]
                cmd.append(url)
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
                if proc.returncode != 0:
                    err = (proc.stderr or proc.stdout or "yt-dlp failed").strip()[-400:]
                    detail = f"download failed: {err}"
                    if cobalt_err:
                        detail = f"cobalt ({cobalt_err}) & yt-dlp ({err})"
                    raise HTTPException(status_code=400, detail=detail)
                files = [p for p in tmp_dir.iterdir() if p.is_file()]
                if not files:
                    raise HTTPException(status_code=400, detail="yt-dlp produced no output file")
                downloaded = files[0]

            data = downloaded.read_bytes()
            sha256 = hashlib.sha256(data).hexdigest()

            conn = _conn()
            try:
                if video_exists(conn, sha256):
                    return {"added": [], "duplicates": [downloaded.name], "caption": req.caption, "auto_started": False}
                safe = _safe_name(downloaded.name)
                dest = cfg.paths.inbox / safe
                if dest.exists():
                    dest = cfg.paths.inbox / f"{dest.stem}_{sha256[:8]}{dest.suffix}"
                shutil.move(str(downloaded), str(dest))
                if add_video(conn, sha256, str(dest), caption=req.caption):
                    ingest_inbox(cfg, conn)
                    if req.auto_run:
                        background.add_task(_run_batch, cfg)
                    return {
                        "added": [sha256],
                        "duplicates": [],
                        "caption": req.caption,
                        "filename": dest.name,
                        "auto_started": req.auto_run,
                    }
                return {"added": [], "duplicates": [downloaded.name], "caption": req.caption, "auto_started": False}
            finally:
                conn.close()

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
        assets_dir = web_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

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
