from __future__ import annotations

import json
from pathlib import Path

from reel2notes.models.note import NoteFrontmatter
from reel2notes.models.writing import BeginnerNote, Conflict, DeepNote, IntermediateNote
from reel2notes.stages.writing import build_prompt, render_level, render_note_markdown

P = lambda text, source="reel": {"text": text, "source": source}  # noqa: E731

BEGINNER = {
    "definition": [P("def", "reel")], "intuition": [P("int", "background")],
    "analogy": P("analogy", "background"), "tiny_example": P("ex", "reel"),
    "why_it_matters": [P("matters", "reel")], "self_check_questions": ["a", "b", "c"], "conflicts": [],
}
INTERMEDIATE = {
    "how_it_works": [P("s1"), P("s2")], "trade_offs": [P("t", "background")],
    "working_code": [{"language": "python", "code": "x=1", "what_it_does": "d", "source": "reel"}],
    "common_mistakes": [P("m", "background")], "when_not_to_use": [P("n", "background")], "conflicts": [],
}
DEEP = {
    "internals": [P("i")], "formal_definition": [P("f", "background")], "edge_cases": [P("e", "background")],
    "performance": [P("p", "background")], "further_reading": ["search for: x"],
    "interview_questions": [{"question": "q", "answer_outline": "a"}] * 5, "conflicts": [],
}


def test_source_tags_rendered() -> None:
    b = BeginnerNote.model_validate(BEGINNER)
    md = render_level("beginner", b)
    assert "[reel] def" in md and "[background] int" in md
    assert "[reel] ex" in md and "[background] analogy" in md


def test_render_note_markdown_three_levels_and_frontmatter() -> None:
    fm = NoteFrontmatter(title="KV cache", source_file="r.mp4", sha256="a" * 64, created="t", status="draft")
    md = render_note_markdown(
        "KV cache", fm,
        BeginnerNote.model_validate(BEGINNER),
        IntermediateNote.model_validate(INTERMEDIATE),
        DeepNote.model_validate(DEEP),
    )
    assert md.startswith("---\n")
    assert "# Beginner" in md and "# Intermediate" in md and "# Deep" in md
    assert "# KV cache" in md
    assert md.count("[reel]") >= 1 and md.count("[background]") >= 1
    assert "[reel]" in md and "[background]" in md


def test_conflicts_section_rendered() -> None:
    b = BeginnerNote.model_validate(dict(BEGINNER, conflicts=[
        {"topic": "complexity", "existing": "O(1)", "incoming": "O(log n)", "resolution_note": "check"}
    ]))
    md = render_level("beginner", b)
    assert "## Conflicts" in md and "complexity" in md and "O(log n)" in md


def test_merge_prompt_and_existing_note() -> None:
    ctx = {
        "primary": "x", "canonical": "x", "understanding_json": "{}", "ocr_text": "",
        "transcript_text": "", "resolution_json": "{}", "existing_note": "OLD CONTENT", "merge": True,
    }
    p = build_prompt("beginner", ctx)
    assert "MERGE MODE" in p and "NEVER delete" in p and "OLD CONTENT" in p
    # no-merge variant doesn't include merge block
    p2 = build_prompt("beginner", {**ctx, "merge": False, "existing_note": None})
    assert "MERGE MODE" not in p2


def test_prompt_rules_present() -> None:
    ctx = {"primary": "x", "canonical": "x", "understanding_json": "{}", "ocr_text": "",
           "transcript_text": "", "resolution_json": "{}", "existing_note": None, "merge": False}
    for level in ("beginner", "intermediate", "deep"):
        p = build_prompt(level, ctx)
        assert "NEVER invent facts" in p
        assert '"reel"' in p and '"background"' in p
    deep = build_prompt("deep", ctx)
    assert "CERTAIN it exists" in deep and "search for: <terms>" in deep
    assert "EXACTLY 5" in deep
    assert "EXACTLY 3" in build_prompt("beginner", ctx)


def test_schemas_validation() -> None:
    # exactly 3 self-check, exactly 5 interview
    import pytest

    with pytest.raises(ValueError):
        BeginnerNote.model_validate(dict(BEGINNER, self_check_questions=["a", "b"]))
    with pytest.raises(ValueError):
        DeepNote.model_validate(dict(DEEP, interview_questions=[{"question": "q", "answer_outline": "a"}] * 4))
    with pytest.raises(ValueError):
        BeginnerNote.model_validate(dict(BEGINNER, definition=[{"text": "x", "source": "internet"}]))


def test_conflict_model() -> None:
    c = Conflict(topic="t", existing="e", incoming="i", resolution_note="r")
    assert c.topic == "t"
