from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reel2notes.api import create_app
from reel2notes.config import AppConfig

SHA_NOTE = "kv-cache"


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "inbox"), "cache": str(tmp_path / "cache"),
                      "vault": str(tmp_path / "vault"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://127.0.0.1:11434", "writer_model": "w", "embedding_model": "nomic-embed-text"},
            "resolve": {"concepts_dir": str(tmp_path / "concepts")},
        }
    )


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    for key in (
        "REEL2NOTES_AUTH_USERNAME",
        "REEL2NOTES_AUTH_PASSWORD",
        "REEL2NOTES_AUTH_SESSION_SECRET",
        "REEL2NOTES_AUTH_COOKIE_SECURE",
        "REEL2NOTES_COBALT_URL",
        "REEL2NOTES_COBALT_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    app = create_app(_cfg(tmp_path))
    return TestClient(app)


def test_upload_same_hash_check_and_caption(client: TestClient, tmp_path: Path) -> None:
    payload = b"fake-video-bytes"
    # two different filenames, same bytes
    files = [
        ("files", ("a.mp4", payload, "video/mp4")),
        ("files", ("b.mp4", payload, "video/mp4")),  # duplicate hash, different name
    ]
    res = client.post("/upload", files=files, data={"caption": "my caption"})
    assert res.status_code == 200
    j = res.json()
    assert len(j["added"]) == 1 and len(j["duplicates"]) == 1  # same hash check
    assert j["caption"] == "my caption"
    # re-upload same bytes again -> duplicate
    res2 = client.post("/upload", files=[("files", ("c.mp4", payload, "video/mp4"))], data={"caption": ""})
    assert res2.json()["added"] == [] and len(res2.json()["duplicates"]) == 1

    jobs = client.get("/jobs").json()
    assert len(jobs) == 1
    sha = jobs[0]["sha256"]
    assert jobs[0]["caption"] == "my caption"
    assert len(jobs[0]["stages"]) == 8  # all stages pending
    # written into inbox, not scraped
    assert list((tmp_path / "inbox").iterdir())


def test_jobs_detail_and_retry(client: TestClient, tmp_path: Path) -> None:
    payload = b"video-bytes-123"
    client.post("/upload", files=[("files", ("r.mp4", payload, "video/mp4"))], data={"caption": ""})
    sha = client.get("/jobs").json()[0]["sha256"]

    detail = client.get(f"/jobs/{sha}").json()
    assert detail["sha256"] == sha and "stages" in detail
    assert client.get("/jobs/" + "0" * 64).status_code == 404

    r = client.post(f"/jobs/{sha}/retry").json()
    assert r["sha256"] == sha and "reset_failed_stages" in r
    assert client.post("/jobs/" + "0" * 64 + "/retry").status_code == 404


def test_notes_listing_and_detail(client: TestClient, tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / (SHA_NOTE + ".md")).write_text(
        "---\ntitle: KV cache\nstatus: needs_review\ngrounding_score: 0.8\ntags: [explainer]\n"
        f"sources: ['[[sources/{'a'*64}]]']\n---\n\n# KV cache\n\n# Beginner\n\n## Definition\n\n[reel] x\n\n# Deep\n\ny\n",
        encoding="utf-8",
    )
    notes = client.get("/notes").json()
    assert any(n["slug"] == SHA_NOTE and n["title"] == "KV cache" and n["status"] == "needs_review" for n in notes)

    one = client.get(f"/notes/{SHA_NOTE}").json()
    assert one["title"] == "KV cache"
    assert "# Beginner" in one["body"] and one["markdown"].startswith("---")
    assert client.get("/notes/nope").status_code == 404


def test_review_queue_semantics_via_notes(client: TestClient, tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "a.md").write_text("---\ntitle: A\nstatus: needs_review\n---\n# A\n", encoding="utf-8")
    (vault / "concepts" / "b.md").write_text("---\ntitle: B\nstatus: published\n---\n# B\n", encoding="utf-8")
    notes = client.get("/notes").json()
    needs = [n for n in notes if n["status"] == "needs_review"]
    assert len(needs) == 1 and needs[0]["slug"] == "a"


def test_run_starts_background(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"n": 0}

    def fake_run_all(*a: object, **k: object) -> list:
        called["n"] += 1
        return []

    import reel2notes.api as api

    monkeypatch.setattr(api, "run_all", fake_run_all)
    res = client.post("/run")
    assert res.status_code == 200 and res.json()["status"] == "started"
    assert called["n"] == 1  # background task ran (TestClient waits)


def test_search_requires_query_and_handles_no_index(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.get("/search?q=").status_code == 400

    class _FakeEmbed:
        def __init__(self, **kw: object) -> None: ...

        def embed(self, model: str, text: str, keep_alive: object = None) -> list[float]:
            return [1.0, 0.0, 0.0]

        def unload(self, model: str, keep_alive: int = 0) -> None: ...

    import reel2notes.api as api

    monkeypatch.setattr(api, "OllamaClient", _FakeEmbed)
    res = client.get("/search?q=cache")
    assert res.status_code == 200
    assert res.json()["query"] == "cache" and res.json()["matches"] == []  # empty index


def test_root_serves_ui_if_present(client: TestClient) -> None:
    r = client.get("/")
    # UI mounted if web/ exists; otherwise 404
    assert r.status_code in (200, 404)


def test_health_endpoint(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_admin_authentication_protects_api_and_serves_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REEL2NOTES_AUTH_USERNAME", "admin")
    monkeypatch.setenv("REEL2NOTES_AUTH_PASSWORD", "a-strong-password")
    monkeypatch.setenv("REEL2NOTES_AUTH_SESSION_SECRET", "test-session-secret-that-is-long-enough")
    monkeypatch.setenv("REEL2NOTES_AUTH_COOKIE_SECURE", "true")
    client = TestClient(create_app(_cfg(tmp_path)), base_url="https://testserver")

    assert client.get("/health").status_code == 200
    login_page = client.get("/")
    assert login_page.status_code == 200
    assert '<div id="root"></div>' in login_page.text
    script = re.search(r'<script type="module" crossorigin src="([^"]+)"', login_page.text)
    assert script is not None
    assert "PRIVATE STUDY SPACE" in client.get(script.group(1)).text
    assert client.get("/api/auth/status").json() == {"enabled": True, "authenticated": False}
    for page in ("/reels", "/reels/abc", "/processing", "/library", "/graph", "/add"):
        response = client.get(page)
        assert response.status_code == 200, page  # SPA shell renders its own sign-in screen
        assert '<div id="root"></div>' in response.text
    for path in ("/jobs", "/notes", "/api/settings", "/api/progress/history"):
        response = client.get(path)
        assert response.status_code == 401
        assert response.json() == {"detail": "authentication required"}
        assert response.headers["cache-control"] == "no-store"  # early 401 is not cacheable
    assert client.post("/run").status_code == 401
    assert client.post("/api/settings", json={}).status_code == 401

    rejected = client.post(
        "/api/auth/login", json={"username": "admin", "password": "wrong-password"}
    )
    assert rejected.status_code == 401
    accepted = client.post(
        "/api/auth/login", json={"username": "admin", "password": "a-strong-password"}
    )
    assert accepted.status_code == 200
    assert "reel2notes_session=" in accepted.headers["set-cookie"]
    assert "httponly" in accepted.headers["set-cookie"].lower()
    assert "secure" in accepted.headers["set-cookie"].lower()
    assert accepted.headers["cache-control"] == "no-store"
    assert client.get("/api/auth/status").json() == {"enabled": True, "authenticated": True}
    assert client.get("/jobs").status_code == 200

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/jobs").status_code == 401


def test_auth_configuration_must_be_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REEL2NOTES_AUTH_USERNAME", "admin")
    monkeypatch.delenv("REEL2NOTES_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("REEL2NOTES_AUTH_SESSION_SECRET", raising=False)
    with pytest.raises(ValueError, match="Set REEL2NOTES_AUTH_USERNAME"):
        create_app(_cfg(tmp_path))


def test_upload_url_downloads_and_dedups(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace

    def _fake_run(cmd: list[str], **_kw: object) -> SimpleNamespace:
        out_tmpl = cmd[cmd.index("-o") + 1]
        out_file = Path(out_tmpl.replace("%(id)s.%(ext)s", "reel123.mp4"))
        out_file.write_bytes(b"fake-reel-bytes")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    r1 = client.post("/upload-url", json={"url": "https://www.instagram.com/reel/abc/", "caption": "cap"})
    assert r1.status_code == 200
    assert len(r1.json()["added"]) == 1

    r2 = client.post("/upload-url", json={"url": "https://www.instagram.com/reel/abc/"})
    assert r2.status_code == 200
    assert r2.json()["added"] == []
    assert len(r2.json()["duplicates"]) == 1


def test_upload_url_surfaces_cobalt_error_code(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import subprocess
    import urllib.error
    from types import SimpleNamespace

    import reel2notes.api as api

    body = json.dumps({"status": "error", "error": {"code": "error.api.auth.key.missing"}}).encode()
    monkeypatch.setenv("REEL2NOTES_COBALT_URL", "http://cobalt.local")

    def fake_urlopen(req: object, **_kw: object) -> object:
        raise urllib.error.HTTPError(getattr(req, "full_url", "http://cobalt.local/"), 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="ERROR: simulated yt-dlp failure"),
    )
    r = client.post("/upload-url", json={"url": "https://www.instagram.com/reel/abc/"})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "error.api.auth.key.missing" in detail  # cobalt's own code, not "HTTP Error 400"
    assert "REEL2NOTES_COBALT_API_KEY" in detail


def test_upload_url_sends_cobalt_api_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    import reel2notes.api as api

    class _Resp:
        def __init__(self, payload: bytes) -> None:
            self._buf = io.BytesIO(payload)

        def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

        def __enter__(self) -> "_Resp":
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

    seen: dict[str, str | None] = {}

    def fake_urlopen(req: object, **_kw: object) -> _Resp:
        full_url = getattr(req, "full_url", "")
        headers = {k.lower(): v for k, v in getattr(req, "headers", {}).items()}
        if full_url.startswith("http://cobalt.local"):
            seen["auth"] = headers.get("authorization")
            return _Resp(
                json.dumps({"status": "tunnel", "url": "http://cdn.local/v.mp4", "filename": "clip.mp4"}).encode()
            )
        return _Resp(b"cobalt-video-bytes")

    monkeypatch.setenv("REEL2NOTES_COBALT_URL", "http://cobalt.local")
    monkeypatch.setenv("REEL2NOTES_COBALT_API_KEY", "test-key")
    monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
    r = client.post("/upload-url", json={"url": "https://www.instagram.com/reel/abc/"})
    assert r.status_code == 200, r.text
    assert seen["auth"] == "Api-Key test-key"
    assert r.json()["filename"] == "clip.mp4"


def test_upload_url_keeps_full_ytdlp_login_error(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from types import SimpleNamespace

    monkeypatch.delenv("REEL2NOTES_COBALT_URL", raising=False)
    stderr = (
        "WARNING: [Instagram] falling back\n"
        "ERROR: [Instagram] abc: Sign in to confirm you're not a bot. Use --cookies-from-browser "
        "or --cookies for the authentication.\n"
    )
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=stderr)
    )
    r = client.post("/upload-url", json={"url": "https://www.instagram.com/reel/abc/"})
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "Sign in to confirm" in detail  # full line, not the truncated tail
    assert "cookies.txt" in detail


def test_cookies_upload_and_status(client: TestClient, tmp_path: Path) -> None:
    initial = client.get("/api/cookies").json()
    assert initial["configured"] is False and initial["age_days"] is None
    assert initial["stale"] is False and initial["stale_after_days"] == 7

    content = "# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc\n"
    r = client.post("/api/cookies", files={"file": ("cookies.txt", content.encode(), "text/plain")})
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["status"] == "saved" and saved["configured"] is True
    assert saved["age_days"] == 0 and saved["stale"] is False and saved["updated_at"]
    assert (tmp_path / "cookies.txt").read_text(encoding="utf-8") == content  # data/ on the server
    assert client.get("/api/cookies").json()["configured"] is True

    bad = client.post("/api/cookies", files={"file": ("cookies.txt", b"not a cookie export", "text/plain")})
    assert bad.status_code == 400


def test_cookies_report_stale_after_a_week(client: TestClient, tmp_path: Path) -> None:
    content = "# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc\n"
    client.post("/api/cookies", files={"file": ("cookies.txt", content.encode(), "text/plain")})
    old = time.time() - 10 * 86400
    os.utime(tmp_path / "cookies.txt", (old, old))

    status = client.get("/api/cookies").json()
    assert status["stale"] is True
    assert 9.9 < status["age_days"] < 10.1
    assert status["updated_at"] is not None


def test_run_single_reel_runs_only_that_video(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import reel2notes.api as api

    client.post("/upload", files=[("files", ("one.mp4", b"single-reel-bytes", "video/mp4"))], data={"caption": ""})
    sha = client.get("/jobs").json()[0]["sha256"]

    calls: dict[str, object] = {}

    def fake_run_all(cfg: object, conn: object, logger: object, *, only_sha256: str | None = None, **kw: object) -> list:
        calls["sha"] = only_sha256
        return []

    monkeypatch.setattr(api, "run_all", fake_run_all)
    r = client.post(f"/jobs/{sha}/run")
    assert r.status_code == 200 and r.json()["sha256"] == sha
    assert calls["sha"] == sha  # scoped to this reel, not the whole batch
    assert client.post("/jobs/" + "0" * 64 + "/run").status_code == 404


def test_select_runnable_can_scope_to_one_video(tmp_path: Path) -> None:
    from reel2notes.db import add_video, connect, select_runnable
    from reel2notes.models.job import Stage

    conn = connect(tmp_path / "scope.db")
    add_video(conn, "a" * 64, "/inbox/a.mp4")
    add_video(conn, "b" * 64, "/inbox/b.mp4")

    scoped = select_runnable(conn, Stage.TRANSCRIBE, (), 3, only_sha256="b" * 64)
    assert [v.sha256 for v in scoped] == ["b" * 64]
    assert len(select_runnable(conn, Stage.TRANSCRIBE, (), 3)) == 2


def test_select_runnable_scope_respects_prerequisites(tmp_path: Path) -> None:
    from reel2notes.db import add_video, connect, mark_running, mark_succeeded, select_runnable
    from reel2notes.models.job import Stage

    conn = connect(tmp_path / "scope-prereq.db")
    a, b = "a" * 64, "b" * 64
    add_video(conn, a, "/inbox/a.mp4")
    add_video(conn, b, "/inbox/b.mp4")
    for sha in (a, b):
        mark_running(conn, sha, Stage.TRANSCRIBE)
        mark_succeeded(conn, sha, Stage.TRANSCRIBE)

    # scoping a stage that has prerequisites must still match the reel
    scoped = select_runnable(conn, Stage.WRITE, (Stage.TRANSCRIBE,), 3, only_sha256=b)
    assert [v.sha256 for v in scoped] == [b]
    assert [v.sha256 for v in select_runnable(conn, Stage.WRITE, (Stage.TRANSCRIBE,), 3)] == [a, b]


def test_settings_get(client: TestClient) -> None:
    r = client.get("/api/settings")
    assert r.status_code == 200
    data = r.json()
    assert "ollama_base_url" in data
    assert "writer_model" in data
    assert "llm_backend" in data


def test_export_anki_endpoint(client: TestClient) -> None:
    r = client.post("/export-anki")
    assert r.status_code == 200
    assert len(r.content) > 0
