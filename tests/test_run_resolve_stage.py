from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, get_stage_run, mark_running, mark_succeeded
from reel2notes.models.job import JobStatus, Stage
from reel2notes.models.resolution import ResolutionDocument
from reel2notes.stages.resolve import run_resolve_stage

SHA = "a" * 64

VALID_U = {
    "topic": "Caching", "one_line_summary": "speed up inference", "core_claim": "c",
    "content_type": "explainer",
    "key_concepts": [
        {"name": "kv cache", "explanation_from_reel": "stores past key/values"},
        {"name": "attention", "explanation_from_reel": "focuses tokens"},
    ],
    "code_snippets": [], "implied_prerequisites": ["transformers"],
    "difficulty_guess": "intermediate", "claims_to_verify": [], "confidence": 0.8,
    "transcript_quality": "good",
}


class _FakeOllama:
    def __init__(self, **kw: object) -> None:
        self.unloaded: list[tuple[str, int]] = []
        self.embed_calls = 0
        self.chat_calls = 0

    def embed(self, model: str, text: str, keep_alive: object = None) -> list[float]:
        self.embed_calls += 1
        return [1.0, 0.0, 0.0]

    def chat(self, model: str, messages: list[dict], *, format_schema: dict | None = None, **kw: object) -> str:
        self.chat_calls += 1
        props = (format_schema or {}).get("properties", {})
        if "canonical_title" in props:
            return json.dumps({"canonical_title": "KV cache"})
        return json.dumps({
            "decision": "new", "reason": "no existing match", "target_note": None,
            "prerequisites": [{"name": "attention", "why": "needed first"}, {"name": "KV cache", "why": "self"}],
        })

    def unload(self, model: str, keep_alive: int = 0) -> None:
        self.unloaded.append((model, keep_alive))


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {
                "inbox": str(tmp_path / "inbox"), "cache": str(tmp_path / "cache"),
                "vault": str(tmp_path / "vault"), "database": str(tmp_path / "d.db"),
            },
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w",
                       "embedding_model": "nomic-embed-text", "resolve_model": "qwen2.5:7b-instruct"},
            "resolve": {"concepts_dir": str(tmp_path / "concepts")},
        }
    )


def test_run_resolve_stage_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    d = cfg.paths.cache / SHA
    d.mkdir(parents=True)
    (d / "understanding.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "My Reel.mp4", "model": "m", "used_transcript": True,
        "used_ocr": True, "used_images": True, "used_frames_count": 1, "created": "t",
        "understanding": VALID_U,
    }), encoding="utf-8")
    cfg.paths.vault.mkdir(parents=True)

    fake_holder: dict[str, _FakeOllama] = {}

    def make(**kw: object) -> _FakeOllama:
        fake_holder["fake"] = _FakeOllama(**kw)
        return fake_holder["fake"]

    monkeypatch.setattr("reel2notes.stages.resolve.OllamaClient", make)

    conn: sqlite3.Connection = connect(cfg.paths.database)
    add_video(conn, SHA, str(tmp_path / "My Reel.mp4"))
    mark_running(conn, SHA, Stage.UNDERSTAND)
    mark_succeeded(conn, SHA, Stage.UNDERSTAND)

    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    result = run_resolve_stage(cfg, conn, logger)

    assert result.processed == 1 and result.failed == 0
    out = d / "resolution.json"
    doc = ResolutionDocument.model_validate_json(out.read_text(encoding="utf-8"))
    assert doc.action == "create"  # decision=new
    assert doc.canonical_title == "KV cache"  # LLM canonicalized
    assert doc.primary_concept == "kv cache"
    assert doc.secondary_concepts == ["attention"]
    assert doc.target_note == "kv-cache"
    assert doc.prerequisites[0].name == "attention" and len(doc.prerequisites) <= 6
    assert get_stage_run(conn, SHA, Stage.RESOLVE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]

    fake = fake_holder["fake"]
    # one model at a time: each model unloaded with keep_alive=0
    models_unloaded = {m for m, k in fake.unloaded if k == 0}
    assert "nomic-embed-text" in models_unloaded and "qwen2.5:7b-instruct" in models_unloaded
    assert fake.embed_calls >= 1

    # flat numpy concept index persisted
    assert (cfg.resolve.concepts_dir / "index.npy").exists()
    assert (cfg.resolve.concepts_dir / "meta.json").exists()
