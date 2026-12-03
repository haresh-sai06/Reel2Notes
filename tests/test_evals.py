from __future__ import annotations

import json
from pathlib import Path

from reel2notes.evals import (
    CONFIG_PRESETS,
    GoldCase,
    concept_hit_rate,
    evaluate_case,
    load_gold_set,
    ocr_code_similarity,
    produced_concepts,
    set_dotted,
    extracted_code,
    grounding_score,
)
from reel2notes.config import AppConfig


def test_concept_hit_rate_pure() -> None:
    assert concept_hit_rate([], []) == 1.0
    assert concept_hit_rate(["KV cache", "CAP theorem"], ["kv cache", "CAP theorem"]) == 1.0
    assert concept_hit_rate(["KV cache", "CAP theorem"], ["kv cache"]) == 0.5
    assert concept_hit_rate(["KV cache"], ["the KV cache layer"]) == 1.0  # contains
    assert concept_hit_rate(["x"], ["y"]) == 0.0


def test_ocr_code_similarity_pure() -> None:
    assert ocr_code_similarity([], []) == 1.0
    assert ocr_code_similarity(["x=1"], []) == 0.0
    assert ocr_code_similarity(["x=1"], ["x=1"]) == 1.0
    assert ocr_code_similarity(["def f():\n  return 1"], ["def f(): return 1"]) == 1.0  # whitespace-insensitive
    assert 0.0 < ocr_code_similarity(["x = 1"], ["x = 2"]) < 1.0


def test_load_gold_set(tmp_path: Path) -> None:
    (tmp_path / "case-01.yaml").write_text(
        "id: case-01\nreel_file: case-01.mp4\nexpected_key_concepts: [a, b]\nexpected_code: ['x=1']\n",
        encoding="utf-8",
    )
    (tmp_path / "_template.yaml").write_text("id: nope", encoding="utf-8")
    cases = load_gold_set(tmp_path)
    assert len(cases) == 1 and cases[0].id == "case-01" and cases[0].expected_key_concepts == ["a", "b"]


def test_repo_gold_scaffold_ten() -> None:
    root = Path(__file__).resolve().parents[1]
    cases = load_gold_set(root / "evals" / "gold")
    assert len(cases) == 10  # case-01..10 scaffolds; user hand-writes + drops reels
    assert all(c.id.startswith("case-") for c in cases)


def test_produced_and_extracted_from_cache(tmp_path: Path) -> None:
    sha = "a" * 64
    d = tmp_path / sha
    d.mkdir(parents=True)
    (d / "understanding.json").write_text(json.dumps({
        "sha256": sha, "source_file": "r.mp4", "model": "m", "used_transcript": True, "used_ocr": True,
        "used_images": True, "used_frames_count": 1, "created": "t",
        "understanding": {"topic": "KV cache", "one_line_summary": "s", "core_claim": "c", "content_type": "explainer",
                          "key_concepts": [{"name": "attention", "explanation_from_reel": "e"}],
                          "code_snippets": [{"language": "python", "code": "x=1", "what_it_does": "d"}],
                          "implied_prerequisites": [], "difficulty_guess": "beginner", "claims_to_verify": [],
                          "confidence": 0.8, "transcript_quality": "good"},
    }), encoding="utf-8")
    (d / "resolution.json").write_text(json.dumps({
        "sha256": sha, "source_file": "r.mp4", "primary_concept": "KV cache", "canonical_title": "KV cache",
        "secondary_concepts": ["attention"], "action": "create", "target_note": None, "related_notes": [],
        "prerequisites": [], "model": "m", "embedding_model": "e", "created": "t",
    }), encoding="utf-8")
    (d / "ocr.json").write_text(json.dumps({
        "sha256": sha, "engine": "paddleocr", "min_confidence": 0.5, "created": "t",
        "frames": [{"frame_index": 0, "frame_file": "f.jpg", "timestamp_seconds": 0.0,
                    "blocks": [{"text": "x=1", "confidence": 0.9, "bbox": [], "likely_code": True}]}],
        "merged_text": "x=1",
    }), encoding="utf-8")
    (d / "verify.json").write_text(json.dumps({
        "sha256": sha, "model": "v", "issues": [], "grounding_score": 0.9, "reel_sentence_count": 1,
        "confirmed_reel_sentences": 1, "status": "ok", "created": "t",
    }), encoding="utf-8")

    produced = produced_concepts(d)
    assert "KV cache" in produced and "attention" in produced
    assert "x=1" in extracted_code(d)  # ocr likely_code + understanding snippet
    assert grounding_score(d) == 0.9

    case = GoldCase(id="c", expected_key_concepts=["KV cache", "attention"], expected_code=["x=1"])
    res = evaluate_case(case, d, seconds=1.0, ok=True)
    assert res.concept_hit_rate == 1.0 and res.ocr_code_similarity == 1.0 and res.grounding_score == 0.9


def test_config_presets_present() -> None:
    for name in ("whisper-medium", "whisper-large", "vlm-3b", "vlm-4b", "writer-8b-local", "writer-8b-api-deep"):
        assert name in CONFIG_PRESETS
    assert ("whisper.model_size", "medium") in CONFIG_PRESETS["whisper-medium"]
    assert ("whisper.model_size", "large-v3") in CONFIG_PRESETS["whisper-large"]
    assert ("write.deep_level_backend", "api") in CONFIG_PRESETS["writer-8b-api-deep"]


def test_set_dotted_pure() -> None:
    cfg = AppConfig.model_validate({
        "paths": {"inbox": "i", "cache": "c", "vault": "v", "database": "d.db"},
        "whisper": {"model_size": "small", "compute_type": "float16"},
        "ollama": {"base_url": "http://x", "writer_model": "w"},
    })
    out = set_dotted(cfg, "whisper.model_size", "medium")
    assert out.whisper.model_size == "medium"
    assert cfg.whisper.model_size == "small"  # original untouched
    assert set_dotted(cfg, "write.deep_level_backend", "api").write.deep_level_backend == "api"
