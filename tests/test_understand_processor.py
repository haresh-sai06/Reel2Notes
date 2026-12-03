from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, get_stage_run, mark_running, mark_succeeded
from reel2notes.models.job import JobStatus, Stage
from reel2notes.models.understanding import ReelUnderstanding, UnderstandingDocument
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.understand import (  # noqa: F401 - registers
    UnderstandProcessor,
    _understand,
    build_understanding_prompt,
    diff_understanding,
    select_frames,
)
from reel2notes.stages.pipeline import StageContext

SHA = "a" * 64

VALID_U = {
    "topic": "Caching",
    "one_line_summary": "s",
    "core_claim": "c",
    "content_type": "tip",
    "key_concepts": [],
    "code_snippets": [],
    "implied_prerequisites": [],
    "difficulty_guess": "beginner",
    "claims_to_verify": [],
    "confidence": 0.8,
    "transcript_quality": "good",
}


def test_select_frames_pure() -> None:
    frames = [Path(f"f{i}.jpg") for i in range(20)]
    assert select_frames(frames, 6) == [Path(p) for p in [f"f{i}.jpg" for i in [0, 4, 7, 11, 15, 19]]] or len(select_frames(frames, 6)) == 6
    out = select_frames(frames, 6)
    assert len(out) == 6 and out[0] == frames[0] and out[-1] == frames[-1]
    assert select_frames(frames, 100) == frames
    assert select_frames(frames, 0) == []
    assert select_frames([], 6) == []


def test_build_understanding_prompt_pure() -> None:
    p = build_understanding_prompt("hello transcript", "on screen text", "noisy", has_images=True)
    assert "hello transcript" in p and "on screen text" in p
    assert "noisy" in p and "images_attached: True" in p
    p2 = build_understanding_prompt("", "", "missing", has_images=False)
    assert "(no transcript available)" in p2 and "(no on-screen text detected)" in p2


def test_diff_understanding_pure() -> None:
    a = ReelUnderstanding.model_validate(VALID_U)
    b = ReelUnderstanding.model_validate(dict(VALID_U, topic="Other", confidence=0.4))
    d = diff_understanding(a, b, label_a="text-only", label_b="with-frames")
    assert "text-only" in d and "with-frames" in d
    assert '"topic"' in d and "-" in d and "+" in d
    assert diff_understanding(a, a, label_a="x", label_b="y").strip() == ""


# ---------- _understand with fake client ----------

class _FakeClient:
    def __init__(self, *, fail_on_images: bool = False, garbage: bool = False) -> None:
        self.fail_on_images = fail_on_images
        self.garbage = garbage
        self.calls: list[dict[str, object]] = []

    def chat(self, model: str, messages: list[dict[str, object]], **kw: object) -> str:
        has_images = bool(messages[1].get("images"))  # type: ignore[attr-defined]
        self.calls.append({"has_images": has_images, "kw": kw})
        if self.fail_on_images and has_images:
            raise RuntimeError("vision model error")
        if self.garbage:
            return "not json"
        return json.dumps(VALID_U)

    def unload(self, model: str, keep_alive: int = 0) -> None:
        pass


def _ctx(tmp_path: Path, client: object, model: str = "qwen2.5vl:3b") -> StageContext:
    cfg = _cfg(tmp_path)
    return StageContext(cfg=cfg, conn=None, logger=SimpleNamespace(),  # type: ignore[arg-type]
                        resources={"client": client, "model": model})


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {
                "inbox": str(tmp_path / "inbox"),
                "cache": str(tmp_path / "cache"),
                "vault": str(tmp_path / "vault"),
                "database": str(tmp_path / "d.db"),
            },
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "m", "understanding_model": "qwen2.5vl:3b"},
        }
    )


def test_understand_with_images_success(tmp_path: Path) -> None:
    fake = _FakeClient()
    # make a tiny real file for base64
    img = tmp_path / "frame_0000.jpg"
    img.write_bytes(b"\xff\xd8\xff\xd9")
    res = _understand(
        _ctx(tmp_path, fake), transcript_text="t", ocr_text="o",
        transcript_quality="good", frames=[img], with_images=True,
    )
    assert res["used_images"] is True and res["image_fallback_used"] is False
    assert fake.calls[0]["has_images"] is True
    u = res["understanding"]
    assert isinstance(u, ReelUnderstanding) and u.topic == "Caching"


def test_understand_image_failure_falls_back_text_only(tmp_path: Path) -> None:
    fake = _FakeClient(fail_on_images=True)
    img = tmp_path / "frame_0000.jpg"
    img.write_bytes(b"\xff\xd8\xff\xd9")
    res = _understand(
        _ctx(tmp_path, fake), transcript_text="t", ocr_text="o",
        transcript_quality="good", frames=[img], with_images=True,
    )
    assert res["image_fallback_used"] is True
    assert res["used_images"] is False
    assert res["image_fallback_reason"] and "vision model error" in str(res["image_fallback_reason"])
    # retried text-only
    assert any(c["has_images"] is False for c in fake.calls)


def test_understand_text_only_mode(tmp_path: Path) -> None:
    fake = _FakeClient()
    res = _understand(
        _ctx(tmp_path, fake), transcript_text="t", ocr_text="o",
        transcript_quality="good", frames=[], with_images=False,
    )
    assert res["used_images"] is False and res["image_fallback_used"] is False
    assert fake.calls[0]["has_images"] is False


# ---------- full stage via run_stage ----------

def _seed(tmp_path: Path) -> AppConfig:
    cfg = _cfg(tmp_path)
    d = cfg.paths.cache / SHA
    (d / "frames").mkdir(parents=True)
    (d / "transcript.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "My Reel.mp4", "language": "en", "duration_seconds": 3.0,
        "model_size": "small", "compute_type": "float16", "created": "t",
        "segments": [{"index": 0, "start": 0.0, "end": 1.0, "text": "hello caching"}],
    }), encoding="utf-8")
    (d / "ocr.json").write_text(json.dumps({
        "sha256": SHA, "engine": "paddleocr", "min_confidence": 0.5, "created": "t",
        "frames": [{"frame_index": 0, "frame_file": "frame_0000.jpg", "timestamp_seconds": 0.0,
                    "blocks": [{"text": "x = 1", "confidence": 0.9, "bbox": [], "likely_code": True}]}],
        "merged_text": "x = 1",
    }), encoding="utf-8")
    (d / "frames" / "frames.json").write_text(json.dumps({
        "sha256": SHA, "video": "My Reel.mp4", "duration_seconds": 3.0, "scene_threshold": 0.4,
        "max_frames": 12, "phash_threshold": 5, "max_long_edge": 1024, "created": "t",
        "frames": [{"index": 0, "timestamp_seconds": 0.0, "file": "frame_0000.jpg", "phash": 1}],
    }), encoding="utf-8")
    (d / "frames" / "frame_0000.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    return cfg


def test_understand_stage_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _seed(tmp_path)
    import reel2notes.stages.understand as u

    monkeypatch.setattr(u, "OllamaClient", lambda **kw: _FakeClient())

    conn: sqlite3.Connection = connect(cfg.paths.database)
    add_video(conn, SHA, str(tmp_path / "My Reel.mp4"))
    # prerequisites succeeded
    for s in (Stage.TRANSCRIBE, Stage.FRAMES, Stage.OCR):
        mark_running(conn, SHA, s)
        mark_succeeded(conn, SHA, s)
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    result = run_stage(Stage.UNDERSTAND, cfg, conn, logger, sleep=lambda s: None)
    assert result.processed == 1 and result.failed == 0

    out = cfg.paths.cache / SHA / "understanding.json"
    doc = UnderstandingDocument.model_validate_json(out.read_text(encoding="utf-8"))
    assert doc.model == "qwen2.5vl:3b"
    assert doc.source_file == "My Reel.mp4"
    assert doc.used_transcript and doc.used_ocr and doc.used_images
    assert doc.used_frames_count >= 1
    assert doc.understanding.topic == "Caching"
    assert get_stage_run(conn, SHA, Stage.UNDERSTAND).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]

    # idempotent
    again = run_stage(Stage.UNDERSTAND, cfg, conn, logger, sleep=lambda s: None)
    assert again.processed == 0 and again.skipped == 0  # already succeeded -> nothing runnable
