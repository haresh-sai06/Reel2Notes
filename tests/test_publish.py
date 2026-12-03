from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, mark_running, mark_succeeded
from reel2notes.models.job import Stage
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.publish import (  # noqa: F401 - registers
    PublishProcessor,
    build_frontmatter,
    extract_body_without_frontmatter,
    rebuild_index_and_moc,
    wikilink,
)

SHA = "a" * 64


def test_wikilink_pure() -> None:
    assert wikilink("KV cache") == "[[KV cache]]"
    assert wikilink("  x  ") == "[[x]]"


def test_build_frontmatter_fields_and_wikilinks() -> None:
    fm = build_frontmatter(
        title="KV cache", aliases=["kv cache", "KV cache"], tags=["explainer", "beginner"],
        status="published", grounding_score=0.83333, sources=["[[sources/" + SHA + "]]"],
        prerequisites=["[[attention]]"], related=["[[cap-theorem]]"], created="t1", updated="t2",
    )
    data = yaml.safe_load(fm)
    assert data["title"] == "KV cache"
    assert "KV cache" not in data["aliases"]  # title excluded
    assert "kv cache" in data["aliases"]
    assert data["tags"] == ["beginner", "explainer"]
    assert data["status"] == "published" and data["grounding_score"] == 0.8333
    assert data["sources"] == ["[[sources/" + SHA + "]]"]
    assert data["prerequisites"] == ["[[attention]]"] and data["related"] == ["[[cap-theorem]]"]
    assert data["created"] == "t1" and data["updated"] == "t2"
    # required keys present
    for k in ("title", "aliases", "tags", "status", "grounding_score", "sources", "prerequisites", "related", "created", "updated"):
        assert k in data


def test_extract_body_without_frontmatter() -> None:
    md = "---\ntitle: x\nstatus: draft\n---\n\n# Body\n\ntext\n"
    assert extract_body_without_frontmatter(md) == "# Body\n\ntext\n"
    assert extract_body_without_frontmatter("# no fm\n") == "# no fm\n"


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "i"), "cache": str(tmp_path / "c"),
                      "vault": str(tmp_path / "v"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
        }
    )


def test_publish_end_to_end_vault_git(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    d = cfg.paths.cache / SHA
    (d / "write").mkdir(parents=True)
    (d / "note.md").write_text(
        f"---\ntitle: KV cache\nsource_file: R.mp4\nsha256: {SHA}\ncreated: t\nstatus: draft\n---\n\n# KV cache\n\n[reel] A cache stores results.\n",
        encoding="utf-8",
    )
    (d / "understanding.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "R.mp4", "model": "m", "used_transcript": True, "used_ocr": True,
        "used_images": True, "used_frames_count": 1, "created": "t",
        "understanding": {"topic": "KV cache", "one_line_summary": "s", "core_claim": "c", "content_type": "explainer",
                          "key_concepts": [{"name": "KV cache", "explanation_from_reel": "e"}, {"name": "attention", "explanation_from_reel": "e"}],
                          "code_snippets": [], "implied_prerequisites": [], "difficulty_guess": "intermediate",
                          "claims_to_verify": [], "confidence": 0.8, "transcript_quality": "good"},
    }), encoding="utf-8")
    (d / "resolution.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "R.mp4", "primary_concept": "KV cache", "canonical_title": "KV cache",
        "secondary_concepts": ["attention"], "action": "create", "target_note": "kv-cache", "related_notes": ["cap-theorem"],
        "prerequisites": [{"name": "attention", "why": "needed", "exists_in_vault": False}],
        "matched_existing": None, "similarity": None, "model": "m", "embedding_model": "e", "created": "t",
    }), encoding="utf-8")
    (d / "verify.json").write_text(json.dumps({
        "sha256": SHA, "model": "v", "issues": [], "grounding_score": 0.9, "reel_sentence_count": 1,
        "confirmed_reel_sentences": 1, "status": "ok", "created": "t",
    }), encoding="utf-8")
    (d / "transcript.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "R.mp4", "language": "en", "duration_seconds": 1.0,
        "model_size": "small", "compute_type": "float16", "created": "t",
        "segments": [{"index": 0, "start": 0.0, "end": 1.0, "text": "caching"}],
    }), encoding="utf-8")

    conn: sqlite3.Connection = connect(cfg.paths.database)
    add_video(conn, SHA, str(tmp_path / "R.mp4"))
    mark_running(conn, SHA, Stage.VERIFY)
    mark_succeeded(conn, SHA, Stage.VERIFY)
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    result = run_stage(Stage.PUBLISH, cfg, conn, logger, sleep=lambda s: None)
    assert result.processed == 1 and result.failed == 0

    vault = cfg.paths.vault
    concept = vault / "concepts" / "kv-cache.md"
    source = vault / "sources" / f"{SHA}.md"
    assert concept.exists() and source.exists()
    assert (vault / "index.md").exists() and (vault / "moc").is_dir()
    assert (vault / ".git").exists()  # git init vault

    md = concept.read_text(encoding="utf-8")
    fm = yaml.safe_load(md.split("---")[1])
    assert fm["title"] == "KV cache" and fm["status"] == "published"
    assert fm["grounding_score"] == 0.9
    assert fm["sources"] == [f"[[sources/{SHA}]]"]
    assert "[[attention]]" in fm["prerequisites"]  # ordered wikilinks
    assert "[[cap-theorem]]" in fm["related"]
    assert "created" in fm and "updated" in fm and isinstance(fm["tags"], list) and isinstance(fm["aliases"], list)
    assert "[reel] A cache stores results." in md  # body verbatim

    src = source.read_text(encoding="utf-8")
    assert "caching" in src and "Understanding" in src and "not copied into the vault" in src
    assert "R.mp4" in src

    # index + MOC generated
    index = (vault / "index.md").read_text(encoding="utf-8")
    assert "[[concepts/kv-cache]]" in index and "## Maps of content" in index
    moc_files = list((vault / "moc").glob("*.md"))
    assert moc_files and any("KV cache" in p.read_text(encoding="utf-8") for p in moc_files)

    # git: one commit per published note + rebuild commit
    log = subprocess.run(["git", "-C", str(vault), "log", "--oneline"], capture_output=True, text=True).stdout
    assert "publish(kv-cache): KV cache" in log
    assert "publish: rebuild index + maps-of-content" in log


def test_rebuild_index_and_moc(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cdir = cfg.paths.vault / "concepts"
    cdir.mkdir(parents=True)
    (cdir / "a.md").write_text("---\ntitle: A\ntags: [x, y]\n---\n# A\n", encoding="utf-8")
    (cdir / "b.md").write_text("---\ntitle: B\ntags: [x]\n---\n# B\n", encoding="utf-8")
    rebuild_index_and_moc(cfg)
    assert (cfg.paths.vault / "index.md").exists()
    assert (cfg.paths.vault / "moc" / "x.md").exists() and (cfg.paths.vault / "moc" / "y.md").exists()
    x = (cfg.paths.vault / "moc" / "x.md").read_text(encoding="utf-8")
    assert "[[concepts/a]]" in x and "[[concepts/b]]" in x
