from __future__ import annotations

from pathlib import Path

import yaml

from reel2notes.models.note import NoteFrontmatter, StudyNote
from reel2notes.models.transcript import Segment, Transcript
from reel2notes.stages.write import (
    build_note_prompt,
    find_transcripts,
    render_frontmatter,
    render_note_markdown,
)

SHA = "b" * 64

TEMPLATE = """---
$frontmatter
---

# $title

## Summary

$summary

## Key points

$key_points

## Example

$example

$example_note

## Background knowledge added by the model

$background_knowledge
"""


def _note(**overrides: object) -> StudyNote:
    base = {
        "topic": "Backprop",
        "summary": "Backprop computes gradients.",
        "key_points": ["chain rule", "caches activations"],
        "example": "adjusting weights",
        "example_from_reel": True,
        "background_knowledge": [],
    }
    base.update(overrides)
    return StudyNote.model_validate(base)


def _fm() -> NoteFrontmatter:
    return NoteFrontmatter(
        title="Backprop",
        source_file="reel.mp4",
        sha256=SHA,
        created="2026-01-01T00:00:00+00:00",
        status="draft",
    )


def test_frontmatter_obsidian_compatible() -> None:
    fm = render_frontmatter(_fm())
    data = yaml.safe_load(fm)
    assert data == {
        "title": "Backprop",
        "source_file": "reel.mp4",
        "sha256": SHA,
        "created": "2026-01-01T00:00:00+00:00",
        "status": "draft",
        "prompt_versions": {},
    }


def test_render_note_markdown_structure() -> None:
    md = render_note_markdown(TEMPLATE, _note(), _fm())
    assert md.startswith("---\n")
    fm_block = md.split("---")[1]
    assert yaml.safe_load(fm_block)["status"] == "draft"
    assert "# Backprop" in md
    assert "- chain rule" in md
    assert "_Example taken from the reel._" in md
    assert "_None added; everything above is based on the reel._" in md


def test_background_knowledge_separated() -> None:
    md = render_note_markdown(
        TEMPLATE, _note(background_knowledge=["extra context", "not in reel"]), _fm()
    )
    assert "- extra context" in md
    assert "- not in reel" in md
    # background appears only in its own section, after key points/example
    assert md.index("## Background knowledge added by the model") < md.index("- extra context")


def test_constructed_example_flagged() -> None:
    md = render_note_markdown(TEMPLATE, _note(example_from_reel=False), _fm())
    assert "_Example constructed by the model; not stated in the reel._" in md


def test_substitution_is_single_pass() -> None:
    # content containing $keys must not be re-substituted
    md = render_note_markdown(TEMPLATE, _note(summary="costs $summary tokens"), _fm())
    assert "costs $summary tokens" in md


def test_build_note_prompt_includes_segments() -> None:
    t = Transcript(
        sha256=SHA,
        source_file="reel.mp4",
        language="en",
        duration_seconds=3.0,
        model_size="small",
        compute_type="float16",
        created="now",
        segments=[Segment(index=0, start=0.0, end=1.25, text="hi there")],
    )
    p = build_note_prompt(t)
    assert "[0.00-1.25] hi there" in p
    assert "reel.mp4" in p
    assert "example_from_reel" in p


def test_find_transcripts(tmp_path: Path) -> None:
    (tmp_path / ("a" * 64)).mkdir()
    (tmp_path / ("a" * 64) / "transcript.json").write_text("{}", encoding="utf-8")
    (tmp_path / ("b" * 64)).mkdir()
    (tmp_path / ("b" * 64) / "other.txt").write_text("x", encoding="utf-8")
    found = find_transcripts(tmp_path)
    assert [p.name for p in found] == ["transcript.json"]
    assert find_transcripts(tmp_path / "missing") == []
