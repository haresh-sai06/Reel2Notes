from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, mark_running, mark_succeeded
from reel2notes.models.job import Stage
from reel2notes.models.verify import VerifyIssue, VerifyOutput
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.verify import (  # noqa: F401 - registers
    VerifyProcessor,
    apply_issues_to_note,
    compute_grounding_score,
    extract_reel_sentences,
    split_sentences,
)

P = lambda text, source="reel": f"[{source}] {text}"  # noqa: E731

NOTE = """---
title: X
status: draft
---

# X

# Beginner

## Definition

[reel] The speed of light is 299792458 m/s.

[reel] Caching reduces latency.

[background] A useful analogy is a notepad.
"""


def test_split_sentences_pure() -> None:
    assert split_sentences("Hello world. Second one! Third? Fourth") == ["Hello world.", "Second one!", "Third?", "Fourth"]
    assert split_sentences("") == []


def test_extract_reel_sentences_pure() -> None:
    sents = extract_reel_sentences(NOTE)
    assert any("speed of light" in s for s in sents)
    assert any("Caching reduces latency" in s for s in sents)
    assert not any("notepad" in s for s in sents)  # [background] excluded
    assert all("[reel]" not in s for s in sents)


def test_compute_grounding_score_pure() -> None:
    reel = ["A claim.", "Another claim.", "Third claim."]
    # no issues -> all confirmed
    assert compute_grounding_score(reel, []) == (1.0, 3, 3)
    # one unsupported matching -> 2/3
    score, total, confirmed = compute_grounding_score(
        reel, [VerifyIssue(type="unsupported_claim", severity="low", sentence="Another claim.")]
    )
    assert score == pytest.approx(2 / 3) and total == 3 and confirmed == 2
    # missing_important_point doesn't reduce grounding
    score, _, _ = compute_grounding_score(
        reel, [VerifyIssue(type="missing_important_point", severity="medium", sentence="omitted thing")]
    )
    assert score == 1.0
    # no reel sentences -> 1.0
    assert compute_grounding_score([], []) == (1.0, 0, 0)
    # exact match required
    score, _, _ = compute_grounding_score(
        reel, [VerifyIssue(type="contradicts_reel", severity="high", sentence="a claim.")]  # not exact
    )
    assert score == 1.0


def test_low_severity_adds_needs_check_high_adds_review_never_rewrites() -> None:
    issue_low = VerifyIssue(type="unsupported_claim", severity="low", sentence="[reel] Caching reduces latency.")
    out = apply_issues_to_note(NOTE, [issue_low], needs_review=False)
    assert "Caching reduces latency. [needs-check]" in out or "Caching reduces latency.[needs-check]" in out or "[needs-check]" in out
    assert "Caching reduces latency." in out  # original text preserved
    assert "status: draft" in out  # not escalated for low
    assert "[!warning] Review needed" not in out

    high = VerifyIssue(type="likely_factual_error", severity="high", sentence="x")
    out2 = apply_issues_to_note(NOTE, [high], needs_review=True)
    assert "status: needs_review" in out2
    assert "[!warning] Review needed" in out2
    # callout at top of body, after frontmatter
    assert out2.index("[!warning] Review needed") < out2.index("# Beginner")
    assert "The speed of light is 299792458 m/s." in out2  # nothing removed


# ---------- injected false sentence ----------

def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "i"), "cache": str(tmp_path / "c"),
                      "vault": str(tmp_path / "v"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w", "verify_model": "qwen2.5:7b-instruct"},
        }
    )


FALSE_SENTENCE = "[reel] The speed of light is 42 km/s."


class _FakeVerifier:
    def __init__(self, **kw: object) -> None:
        self.received_messages: list[list[dict]] = []
        self.unloaded_with: int | None = None

    def chat_validated(self, model: str, messages: list[dict], schema: type, **kw: object) -> VerifyOutput:
        self.received_messages.append(messages)
        return VerifyOutput(issues=[
            VerifyIssue(type="likely_factual_error", severity="high", sentence=FALSE_SENTENCE),
        ])

    def unload(self, model: str, keep_alive: int = 0) -> None:
        self.unloaded_with = keep_alive


def test_injected_false_sentence_is_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    sha = "a" * 64
    d = cfg.paths.cache / sha
    (d / "write").mkdir(parents=True)
    note_md = NOTE.replace(
        "[reel] Caching reduces latency.", FALSE_SENTENCE  # inject deliberately false sentence
    )
    (d / "note.md").write_text(note_md, encoding="utf-8")
    (d / "transcript.json").write_text(json.dumps({
        "sha256": sha, "source_file": "R.mp4", "language": "en", "duration_seconds": 1.0,
        "model_size": "small", "compute_type": "float16", "created": "t",
        "segments": [{"index": 0, "start": 0.0, "end": 1.0, "text": "the speed of light is 299792458 m/s"}],
    }), encoding="utf-8")
    cfg.paths.vault.mkdir(parents=True)
    (cfg.paths.vault / "x.md").write_text(note_md, encoding="utf-8")

    holder: dict[str, _FakeVerifier] = {}
    import reel2notes.stages.verify as v

    monkeypatch.setattr(v, "OllamaClient", lambda **kw: holder.setdefault("c", _FakeVerifier(**kw)))

    conn: sqlite3.Connection = connect(cfg.paths.database)
    add_video(conn, sha, str(tmp_path / "R.mp4"))
    mark_running(conn, sha, Stage.WRITE)
    mark_succeeded(conn, sha, Stage.WRITE)
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    result = run_stage(Stage.VERIFY, cfg, conn, logger, sleep=lambda s: None)
    assert result.processed == 1 and result.failed == 0

    doc = json.loads((d / "verify.json").read_text(encoding="utf-8"))
    # the verifier flags the injected false sentence
    assert len(doc["issues"]) == 1
    issue = doc["issues"][0]
    assert issue["type"] == "likely_factual_error" and issue["severity"] == "high"
    assert issue["sentence"] == FALSE_SENTENCE  # exact sentence
    # high severity -> needs_review + grounding drop
    assert doc["status"] == "needs_review"
    assert doc["grounding_score"] < 1.0
    # rendered note got review callout; original false sentence NOT silently rewritten
    rendered = (d / "note.md").read_text(encoding="utf-8")
    assert "[!warning] Review needed" in rendered and "status: needs_review" in rendered
    assert "The speed of light is 42 km/s." in rendered

    # FRESH CONTEXT: verifier got only evidence + note; no writer reasoning
    msgs = holder["c"].received_messages[0]
    assert len(msgs) == 2 and msgs[0]["role"] == "system" and msgs[1]["role"] == "user"
    user = msgs[1]["content"]
    assert "GENERATED NOTE" in user and "REEL EVIDENCE" in user
    assert "299792458" in user  # transcript evidence provided
    assert holder["c"].unloaded_with == 0
