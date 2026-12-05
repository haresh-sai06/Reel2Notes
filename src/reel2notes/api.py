from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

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
from reel2notes.llm import effective_embedding_model, make_llm_client
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.models.job import Stage
from reel2notes.stages.common import free_gpu_memory
from reel2notes.stages.concept_index import FlatNumpyIndex
from reel2notes.stages.ingest import ingest_inbox
from reel2notes.stages.pipeline import run_all
from reel2notes.stages.publish import extract_body_without_frontmatter
from reel2notes.ui.events import bus

_REPO_WEB = Path(__file__).resolve().parent.parent.parent / "web"
_WEB_DIR = _REPO_WEB if _REPO_WEB.exists() else (Path.cwd() / "web")
_RUN_LOCK = threading.Lock()


class UploadUrlRequest(BaseModel):
    url: str = Field(min_length=1)
    caption: str = ""
    cookies_from_browser: str = ""
    auto_run: bool = False


class LoginRequest(BaseModel):
    username: str = Field(max_length=256)
    password: str = Field(max_length=256)


_COBALT_HINTS = {
    "error.api.rate_exceeded": "cobalt rate limit reached; wait and retry",
    "error.api.link.invalid": "cobalt could not parse this link; check the URL is public",
    "error.api.link.unsupported": "cobalt does not support this link",
}


def _cobalt_error(payload: dict[str, Any]) -> str:
    """Human-readable message from cobalt's `{status: error, error: {code, context}}` body."""
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    context = error.get("context") if isinstance(error, dict) else None
    if not code:
        return f"cobalt error: {json.dumps(payload)[:300]}"
    hint = _COBALT_HINTS.get(code)
    if hint is None and code.startswith("error.api.auth."):
        hint = "this cobalt instance uses Api-Key auth; set or replace REEL2NOTES_COBALT_API_KEY"
    message = f"cobalt {code}" + (f" ({json.dumps(context)[:200]})" if context else "")
    return f"{message}: {hint}" if hint else message


def _cobalt_request(endpoint: str, url: str) -> dict[str, Any]:
    """POST to cobalt v10; raise with cobalt's own error code instead of a bare HTTP error."""
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    api_key = os.environ.get("REEL2NOTES_COBALT_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Api-Key {api_key}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps({"url": url}).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(body)
        except ValueError as parse_exc:
            raise RuntimeError(f"cobalt HTTP {exc.code}: {body.strip()[:300] or exc.reason}") from parse_exc
        if isinstance(payload, dict):
            raise RuntimeError(_cobalt_error(payload)) from exc
        raise RuntimeError(f"cobalt HTTP {exc.code}: {body.strip()[:300]}") from exc
    return payload


def _download_with_cobalt(url: str, dest_dir: Path, cobalt_url: str) -> Path:
    """Resolve and download media URL via a self-hosted Cobalt instance."""
    endpoint = cobalt_url.rstrip("/") + "/"
    payload = _cobalt_request(endpoint, url)
    if payload.get("status") == "error":
        raise RuntimeError(_cobalt_error(payload))
    stream_url = payload.get("url")
    if not stream_url:
        raise RuntimeError(f"cobalt returned status {payload.get('status')!r} without a download url")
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


_COOKIE_STALE_AFTER_DAYS = 7


def _cookie_freshness(path: Path, now: datetime | None = None) -> dict[str, Any]:
    """Age of the stored cookies.txt so stale cookies are visible before a fetch fails."""
    if not path.exists():
        return {
            "configured": False,
            "bytes": 0,
            "updated_at": None,
            "age_days": None,
            "stale": False,
            "stale_after_days": _COOKIE_STALE_AFTER_DAYS,
        }
    stat = path.stat()
    updated = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
    age_days = ((now or datetime.now(timezone.utc)) - updated).total_seconds() / 86400
    return {
        "configured": True,
        "bytes": stat.st_size,
        "updated_at": updated.isoformat(),
        "age_days": round(age_days, 2),
        "stale": age_days > _COOKIE_STALE_AFTER_DAYS,
        "stale_after_days": _COOKIE_STALE_AFTER_DAYS,
    }


def _looks_like_netscape_cookies(text: str) -> bool:
    """Netscape cookies.txt: a header comment or 7 tab-separated fields per line."""
    if "# Netscape HTTP Cookie File" in text or "# HTTP Cookie File" in text:
        return True
    return any(
        line.count("\t") >= 6 for line in text.splitlines() if line.strip() and not line.startswith("#")
    )


def _ytdlp_failure(stderr: str, stdout: str, cookies_file: Path) -> str:
    """Keep yt-dlp's full ERROR line and add a hint when the post needs a login session."""
    text = f"{stderr or ''}\n{stdout or ''}"
    errors = [line.strip() for line in text.splitlines() if line.strip().startswith("ERROR:")]
    message = errors[-1] if errors else (text.strip()[-400:] or "yt-dlp failed")
    lowered = message.lower()
    if "no module named" in lowered and "yt_dlp" in lowered:
        return "yt-dlp is not installed for this Python: pip install yt-dlp"
    if any(
        marker in lowered
        for marker in ("sign in", "login", "log in", "cookies", "authentication", "private")
    ):
        message += (
            " - the post needs a logged-in session: pick a browser in the cookies dropdown "
            "(only when the API runs on your machine), or save an exported cookies.txt to "
            f"{cookies_file}"
        )
    return message


def create_app(cfg: AppConfig) -> FastAPI:
    app = FastAPI(title="reel2notes", description="Local-first saved-reel study notes")
    auth_username = os.environ.get("REEL2NOTES_AUTH_USERNAME", "").strip()
    auth_password = os.environ.get("REEL2NOTES_AUTH_PASSWORD", "")
    session_secret = os.environ.get("REEL2NOTES_AUTH_SESSION_SECRET", "")
    auth_configured = (bool(auth_username), bool(auth_password), bool(session_secret))
    if any(auth_configured) and not all(auth_configured):
        raise ValueError(
            "Set REEL2NOTES_AUTH_USERNAME, REEL2NOTES_AUTH_PASSWORD, and "
            "REEL2NOTES_AUTH_SESSION_SECRET together"
        )
    auth_enabled = all(auth_configured)
    cookie_secure = True
    if auth_enabled:
        if len(auth_password) < 12:
            raise ValueError("REEL2NOTES_AUTH_PASSWORD must be at least 12 characters")
        if len(session_secret) < 32:
            raise ValueError("REEL2NOTES_AUTH_SESSION_SECRET must be at least 32 characters")
        secure_setting = os.environ.get("REEL2NOTES_AUTH_COOKIE_SECURE", "true").strip().lower()
        if secure_setting not in {"true", "false"}:
            raise ValueError("REEL2NOTES_AUTH_COOKIE_SECURE must be 'true' or 'false'")
        cookie_secure = secure_setting == "true"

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

    @app.middleware("http")
    async def require_authentication(request: Request, call_next: Any) -> Any:
        path = request.url.path
        public_path = path in {
            "/",
            "/health",
            "/api/auth/status",
            "/api/auth/login",
            "/api/auth/logout",
        }
        public_static = path.startswith(("/static/", "/assets/"))
        # App shell routes: the SPA renders its own sign-in screen, and every
        # data endpoint behind it still requires a session.
        public_page = path.startswith(("/reels", "/processing", "/library", "/graph", "/add"))
        if auth_enabled and not public_path and not public_static and not public_page:
            if request.session.get("username") != auth_username:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "authentication required"},
                    headers={"Cache-Control": "no-store"},
                )
        response = await call_next(request)
        if auth_enabled and not public_static:
            response.headers["Cache-Control"] = "no-store"
        return response

    if auth_enabled:
        app.add_middleware(
            SessionMiddleware,
            secret_key=session_secret,
            session_cookie="reel2notes_session",
            max_age=12 * 60 * 60,
            same_site="lax",
            https_only=cookie_secure,
        )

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

    # ---------------- authentication ----------------
    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        authenticated = not auth_enabled or request.session.get("username") == auth_username
        return {"enabled": auth_enabled, "authenticated": authenticated}

    @app.post("/api/auth/login")
    def login(payload: LoginRequest, request: Request) -> dict[str, bool]:
        if not auth_enabled:
            return {"authenticated": True}
        username_matches = hmac.compare_digest(
            payload.username.encode("utf-8"), auth_username.encode("utf-8")
        )
        password_matches = hmac.compare_digest(
            payload.password.encode("utf-8"), auth_password.encode("utf-8")
        )
        if not (username_matches and password_matches):
            raise HTTPException(status_code=401, detail="invalid username or password")
        request.session.clear()
        request.session["username"] = auth_username
        return {"authenticated": True}

    @app.post("/api/auth/logout")
    def logout(request: Request) -> dict[str, bool]:
        if auth_enabled:
            request.session.clear()
        return {"authenticated": not auth_enabled}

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
                cookies_file = cfg.paths.inbox.parent / "cookies.txt"
                cmd = [
                    sys.executable, "-m", "yt_dlp",
                    "--no-playlist",
                    "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
                    "--merge-output-format", "mp4",
                    "-o", str(tmp_dir / "%(id)s.%(ext)s"),
                ]
                if req.cookies_from_browser.strip():
                    cmd += ["--cookies-from-browser", req.cookies_from_browser.strip()]
                elif cookies_file.exists():
                    cmd += ["--cookies", str(cookies_file)]
                cmd.append(url)
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
                except subprocess.TimeoutExpired as exc:
                    raise HTTPException(status_code=400, detail=f"download failed: yt-dlp timed out after {exc.timeout:g}s") from exc
                except OSError as exc:
                    raise HTTPException(status_code=400, detail=f"download failed: could not run yt-dlp ({exc})") from exc
                if proc.returncode != 0:
                    err = _ytdlp_failure(proc.stderr or "", proc.stdout or "", cookies_file)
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

    # ---------------- cookies (URL ingest auth) ----------------
    def _cookies_path() -> Path:
        return cfg.paths.inbox.parent / "cookies.txt"

    @app.post("/api/cookies")
    async def upload_cookies(file: UploadFile = File(...)) -> dict[str, Any]:
        """Store the Netscape cookies.txt that yt-dlp uses for login-walled posts."""
        data = await file.read()
        if len(data) > 2 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="cookies file is larger than 2 MiB")
        text = data.decode("utf-8", "replace")
        if not _looks_like_netscape_cookies(text):
            raise HTTPException(
                status_code=400,
                detail="not a Netscape cookies.txt export (use a 'Get cookies.txt' browser extension)",
            )
        dest = _cookies_path()
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(dest)
        return {"status": "saved", **_cookie_freshness(dest)}

    @app.get("/api/cookies")
    def cookies_status() -> dict[str, Any]:
        return _cookie_freshness(_cookies_path())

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

    @app.post("/jobs/{sha}/run")
    def run_one(sha: str, background: BackgroundTasks) -> dict[str, Any]:
        """Run the pipeline for a single reel (per-reel Run button)."""
        conn = _conn()
        try:
            if get_video(conn, sha) is None:
                raise HTTPException(status_code=404, detail="unknown sha256")
            reset_video(conn, sha)  # failed stages become pending so Run actually runs
        finally:
            conn.close()
        background.add_task(_run_batch, cfg, sha)
        return {"status": "started", "sha256": sha}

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
        client = (
            make_llm_client(cfg)
            if cfg.llm.backend == "api"
            else OllamaClient(base_url=ocfg.base_url, timeout_seconds=ocfg.request_timeout_seconds)
        )
        emb_model = effective_embedding_model(cfg)
        index = FlatNumpyIndex(cfg.resolve.concepts_dir)
        try:
            vector = client.embed(emb_model, q, keep_alive=ocfg.keep_alive)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"embedding model unavailable: {exc}") from exc
        finally:
            client.unload(emb_model, keep_alive=ocfg.unload_keep_alive)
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
        """Start a full batch in a background worker (or launch AWS GPU spot if configured)."""
        spot_bucket = os.environ.get("REEL2NOTES_SPOT_BUCKET", "").strip()
        if spot_bucket:
            background.add_task(_launch_spot_worker, cfg, spot_bucket)
            return {"status": "spot_launching", "stage": "all", "bucket": spot_bucket}
        background.add_task(_run_batch, cfg)
        return {"status": "started", "stage": "all"}

    @app.get("/api/progress/stream")
    async def progress_stream() -> StreamingResponse:
        """Server-sent events for live per-reel / per-stage pipeline progress.

        Replays recent history on connect so a fresh UI snapshot is consistent,
        then streams `job_started | job_succeeded | job_failed | job_skipped_cached`
        events emitted by the synchronous pipeline (thread-safe bus).
        """
        async def event_generator() -> str:
            async for payload in bus.subscribe():
                yield f"data: {payload}\n\n"

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    @app.get("/api/progress/history")
    def progress_history() -> dict[str, Any]:
        """Return recent progress events for initial UI hydration."""
        return {"events": bus.history()}

    @app.post("/sync-pull")
    def sync_pull() -> dict[str, Any]:
        """Pull finished DB, vault, and concepts from S3 onto this serving node."""
        spot_bucket = os.environ.get("REEL2NOTES_SPOT_BUCKET", "").strip()
        if not spot_bucket:
            return {"status": "skipped", "reason": "REEL2NOTES_SPOT_BUCKET not set"}
        count = _s3_sync_pull(cfg, spot_bucket)
        return {"status": "ok", "downloaded_files": count}

    # ---------------- anki export & settings ----------------
    @app.post("/export-anki")
    @app.get("/export-anki")
    def export_anki_endpoint() -> FileResponse:
        """Build an Anki .apkg from published vault notes and return it for download."""
        from reel2notes.stages.anki import export_anki

        out_dir = cfg.paths.cache / "_anki"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / "reel2notes.apkg"
        try:
            export_anki(cfg.paths.vault, cfg.paths.cache, out_path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"Anki export failed: {exc}") from exc
        return FileResponse(path=str(out_path), filename="reel2notes.apkg", media_type="application/octet-stream")

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return {
            "ollama_base_url": cfg.ollama.base_url,
            "writer_model": cfg.ollama.writer_model,
            "understanding_model": cfg.ollama.understanding_model,
            "embedding_model": cfg.ollama.embedding_model,
            "deep_level_backend": cfg.write.deep_level_backend,
            "llm_backend": cfg.llm.backend,
        }

    @app.post("/api/settings")
    def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
        import yaml

        cfg_path = Path("config.yaml")
        if not cfg_path.exists():
            raise HTTPException(status_code=404, detail="config.yaml not found")
        try:
            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            if "ollama_base_url" in payload and payload["ollama_base_url"]:
                raw.setdefault("ollama", {})["base_url"] = str(payload["ollama_base_url"]).strip()
            if "writer_model" in payload and payload["writer_model"]:
                raw.setdefault("ollama", {})["writer_model"] = str(payload["writer_model"]).strip()
            if "understanding_model" in payload and payload["understanding_model"]:
                raw.setdefault("ollama", {})["understanding_model"] = str(payload["understanding_model"]).strip()
            if "embedding_model" in payload and payload["embedding_model"]:
                raw.setdefault("ollama", {})["embedding_model"] = str(payload["embedding_model"]).strip()
            if "deep_level_backend" in payload and payload["deep_level_backend"] in ("local", "api"):
                raw.setdefault("write", {})["deep_level_backend"] = payload["deep_level_backend"]
            if "llm_backend" in payload and payload["llm_backend"] in ("local", "api"):
                raw.setdefault("llm", {})["backend"] = payload["llm_backend"]
            AppConfig.model_validate(raw)
            cfg_path.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"config.yaml is read-only: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"invalid settings: {exc}") from exc
        return {"status": "saved", "settings": get_settings()}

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

        @app.get("/{page:path}", response_class=HTMLResponse)
        def spa_page(page: str) -> HTMLResponse:
            """Client-side routes (/reels, /notes/<slug>, ...) fall back to the SPA."""
            if page.startswith(("api/", "assets/", "static/")) or "." in Path(page).name:
                raise HTTPException(status_code=404, detail="Not Found")
            return HTMLResponse((web_dir / "index.html").read_text(encoding="utf-8"))

    return app


def _run_batch(cfg: AppConfig, only_sha256: str | None = None) -> None:
    """Background worker: ingest + run all stages, one at a time. No model swapping.

    `only_sha256` runs a single reel instead of the whole batch (spot launch is
    batch-only, since the spot worker syncs and processes everything).
    """
    spot_bucket = os.environ.get("REEL2NOTES_SPOT_BUCKET", "").strip()
    if spot_bucket and only_sha256 is None:
        _launch_spot_worker(cfg, spot_bucket)
        return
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
            if only_sha256 is None:
                ingest_inbox(cfg, conn)
            run_all(cfg, conn, _NullLogger(), only_sha256=only_sha256)
        finally:
            conn.close()
    finally:
        free_gpu_memory(None)
        gpu_lock.release()
        _RUN_LOCK.release()


def _s3_sync_push(cfg: AppConfig, bucket: str) -> None:
    import boto3

    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION", "ap-south-2"))
    data_root = cfg.paths.database.parent
    for sub in (cfg.paths.inbox, cfg.paths.vault, cfg.resolve.concepts_dir):
        if not sub.exists():
            continue
        for p in sub.rglob("*"):
            if p.is_file():
                rel = p.relative_to(data_root).as_posix()
                s3.upload_file(str(p), bucket, f"data/{rel}")
    if cfg.paths.database.exists():
        s3.upload_file(str(cfg.paths.database), bucket, f"data/{cfg.paths.database.name}")


def _s3_sync_pull(cfg: AppConfig, bucket: str) -> int:
    import boto3

    s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION", "ap-south-2"))
    data_root = cfg.paths.database.parent
    paginator = s3.get_paginator("list_objects_v2")
    downloaded = 0
    for page in paginator.paginate(Bucket=bucket, Prefix="data/"):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            rel = key[len("data/"):]
            if not rel or rel.startswith("cache/") or rel.startswith("inbox/"):
                continue
            dest = data_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, key, str(dest))
            downloaded += 1
    return downloaded


def _launch_spot_worker(cfg: AppConfig, bucket: str) -> str | None:
    import base64
    import boto3

    region = os.environ.get("AWS_REGION", "ap-south-2")
    ec2 = boto3.client("ec2", region_name=region)
    existing = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": ["reel2notes-gpu-spot"]},
            {"Name": "instance-state-name", "Values": ["pending", "running"]},
        ]
    )
    for res in existing.get("Reservations", []):
        for inst in res.get("Instances", []):
            return inst["InstanceId"]

    _s3_sync_push(cfg, bucket)

    if cfg.llm.backend == "api":
        ami_id = os.environ.get("REEL2NOTES_SPOT_AMI", "ami-07cc37815948f1508")
        instance_type = os.environ.get("REEL2NOTES_SPOT_INSTANCE_TYPE", "m7i-flex.large")
        sg_id = os.environ.get("REEL2NOTES_SPOT_SG", "sg-0304688ee7eac18e3")
        key_name = os.environ.get("REEL2NOTES_SPOT_KEY", "reel2notes-key")
        serve_url = os.environ.get("REEL2NOTES_SERVE_URL", "http://YOUR_API_HOST")
        api_key = os.environ.get(cfg.llm.api_key_env, "")

        user_data = f"""#!/bin/bash
set -uxo pipefail
trap 'aws s3 sync /opt/reel2notes/data s3://{bucket}/data || true; aws s3 cp /var/log/cloud-init-output.log s3://{bucket}/logs/last-worker.log || true; curl -sS -X POST {serve_url}/sync-pull || true; shutdown -h now' EXIT

apt-get update -y
apt-get install -y python3-venv python3-pip ffmpeg git
snap install aws-cli --classic

mkdir -p /opt/reel2notes/data
ln -sfn /opt/reel2notes/data /data
cd /opt/reel2notes
aws s3 cp s3://{bucket}/deploy/reel2notes-deploy.tar.gz /tmp/reel2notes-deploy.tar.gz
tar -xzf /tmp/reel2notes-deploy.tar.gz -C /opt/reel2notes
aws s3 sync s3://{bucket}/data /opt/reel2notes/data

python3 -m venv /opt/venv
/opt/venv/bin/pip install -q --upgrade pip
/opt/venv/bin/pip install -q -e . faster-whisper==1.2.1 av==18.1.1 rapidocr_onnxruntime genanki boto3
export REEL2NOTES_LLM_BACKEND=api
export REEL2NOTES_LLM_API_MODEL={cfg.llm.api_model}
export REEL2NOTES_LLM_API_EMBEDDING_MODEL={cfg.llm.api_embedding_model}
export REEL2NOTES_LLM_API_BASE_URL={cfg.llm.api_base_url}
export REEL2NOTES_WHISPER_DEVICE=cpu
export REEL2NOTES_WHISPER_COMPUTE_TYPE=int8
export REEL2NOTES_OCR_ENGINE=rapidocr
export REEL2NOTES_FFMPEG_BINARY=ffmpeg
export {cfg.llm.api_key_env}={api_key}
export REEL2NOTES_PATHS_INBOX=/opt/reel2notes/data/inbox
export REEL2NOTES_PATHS_CACHE=/opt/reel2notes/data/cache
export REEL2NOTES_PATHS_VAULT=/opt/reel2notes/data/vault
export REEL2NOTES_PATHS_DATABASE=/opt/reel2notes/data/reel2notes.db
export REEL2NOTES_RESOLVE_CONCEPTS_DIR=/opt/reel2notes/data/concepts

/opt/venv/bin/python -m reel2notes --config /opt/reel2notes/config.yaml worker --once
"""
        resp = ec2.run_instances(
            ImageId=ami_id,
            InstanceType=instance_type,
            MinCount=1,
            MaxCount=1,
            KeyName=key_name,
            SecurityGroupIds=[sg_id],
            IamInstanceProfile={"Name": "reel2notes-ec2-role"},
            InstanceInitiatedShutdownBehavior="terminate",
            BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 30, "VolumeType": "gp3"}}],
            TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": "reel2notes-gpu-spot"}]}],
            UserData=base64.b64encode(user_data.encode("utf-8")).decode("ascii"),
        )
        return resp["Instances"][0]["InstanceId"]

    ami_id = os.environ.get("REEL2NOTES_SPOT_AMI", "ami-01a56cc6b83333267")
    instance_type = os.environ.get("REEL2NOTES_SPOT_INSTANCE_TYPE", "g6.xlarge")
    sg_id = os.environ.get("REEL2NOTES_SPOT_SG", "sg-0304688ee7eac18e3")
    key_name = os.environ.get("REEL2NOTES_SPOT_KEY", "reel2notes-key")
    serve_url = os.environ.get("REEL2NOTES_SERVE_URL", "http://YOUR_API_HOST")

    user_data = f"""#!/bin/bash
set -uxo pipefail
trap 'aws s3 sync /opt/reel2notes/data s3://{bucket}/data || true; curl -sS -X POST {serve_url}/sync-pull || true; shutdown -h now' EXIT

pip3 install -q awscli
curl -fsSL https://ollama.com/install.sh | sh
nohup ollama serve >/var/log/ollama.log 2>&1 &
for i in $(seq 1 30); do curl -sf http://127.0.0.1:11434/api/tags && break; sleep 2; done

ollama pull {cfg.ollama.understanding_model}
ollama pull {cfg.ollama.writer_model}
ollama pull {cfg.ollama.embedding_model}

mkdir -p /opt/reel2notes/data
ln -sfn /opt/reel2notes/data /data
cd /opt/reel2notes
aws s3 cp s3://{bucket}/deploy/reel2notes-deploy.tar.gz /tmp/reel2notes-deploy.tar.gz
tar -xzf /tmp/reel2notes-deploy.tar.gz -C /opt/reel2notes
aws s3 sync s3://{bucket}/data /opt/reel2notes/data

docker build -f Dockerfile.worker -t reel2notes-worker:aws .
docker run --rm --gpus all --network host \\
  -e REEL2NOTES_OLLAMA_BASE_URL=http://127.0.0.1:11434 \\
  -v /opt/reel2notes/data:/data \\
  -v /opt/reel2notes/config.yaml:/app/config.yaml:ro \\
  reel2notes-worker:aws \\
  python -m reel2notes --config /app/config.yaml worker --once
"""
    resp = ec2.run_instances(
        ImageId=ami_id,
        InstanceType=instance_type,
        MinCount=1,
        MaxCount=1,
        KeyName=key_name,
        SecurityGroupIds=[sg_id],
        IamInstanceProfile={"Name": "reel2notes-ec2-role"},
        InstanceMarketOptions={"MarketType": "spot"},
        InstanceInitiatedShutdownBehavior="terminate",
        BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 80, "VolumeType": "gp3"}}],
        TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": "reel2notes-gpu-spot"}]}],
        UserData=base64.b64encode(user_data.encode("utf-8")).decode("ascii"),
    )
    return resp["Instances"][0]["InstanceId"]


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
