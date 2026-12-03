from __future__ import annotations

import json
from pathlib import Path

from reel2notes.config import AppConfig
from reel2notes.models.job import Stage, Video
from reel2notes.stages.writing import _load_inputs

SHA = "a" * 64


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": "i", "cache": str(tmp_path / "c"), "vault": str(tmp_path / "v"),
                      "database": "d.db"},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
        }
    )


def test_merge_detection_and_existing_note(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    d = cfg.paths.cache / SHA
    d.mkdir(parents=True)
    (d / "resolution.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "R.mp4", "primary_concept": "KV cache",
        "canonical_title": "KV cache", "secondary_concepts": [], "action": "merge",
        "target_note": "kv-cache", "related_notes": [], "prerequisites": [],
        "matched_existing": "KV cache", "similarity": 0.95, "model": "m", "embedding_model": "e", "created": "t",
    }), encoding="utf-8")
    cfg.paths.vault.mkdir(parents=True)
    existing = cfg.paths.vault / "kv-cache.md"
    existing.write_text("# KV cache\n\n## Definition\n\noriginal content\n", encoding="utf-8")

    video = Video(sha256=SHA, path=str(tmp_path / "R.mp4"), added_at="t")
    inp = _load_inputs(cfg, video)

    assert inp.merge is True
    assert inp.target_note == "kv-cache"
    assert inp.existing_note is not None and "original content" in inp.existing_note
    assert inp.existing_note_path == existing
    assert inp.primary == "KV cache" and inp.canonical == "KV cache"


def test_no_resolution_means_create(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    d = cfg.paths.cache / SHA
    d.mkdir(parents=True)
    video = Video(sha256=SHA, path=str(tmp_path / "My Reel.mp4"), added_at="t")
    inp = _load_inputs(cfg, video)
    assert inp.merge is False and inp.target_note is None and inp.existing_note is None
    assert inp.source_file == "My Reel.mp4"
