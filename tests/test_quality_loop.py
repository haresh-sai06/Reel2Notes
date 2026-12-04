from __future__ import annotations

from pathlib import Path

from reel2notes.config import QualityLoopConfig, load_config
from reel2notes.models.verify import VerifyDocument, VerifyIssue
from reel2notes.stages.quality_loop import (
    QualityLoopGraph,
    QualityLoopState,
    build_rewrite_feedback,
)

SHA = "a" * 64


def _make_verify_doc(
    *,
    grounding_score: float = 1.0,
    issues: list[VerifyIssue] | None = None,
    status: str = "ok",
) -> VerifyDocument:
    return VerifyDocument(
        sha256=SHA,
        model="qwen2.5:7b-instruct",
        issues=issues or [],
        grounding_score=grounding_score,
        reel_sentence_count=5,
        confirmed_reel_sentences=int(5 * grounding_score),
        status=status,
        created="2026-01-01T00:00:00Z",
    )


def test_quality_loop_passes_without_rewrite():
    graph = QualityLoopGraph()
    published: list[str] = []

    state = graph.run(
        SHA,
        write_fn=lambda s: None,
        verify_fn=lambda s: _make_verify_doc(grounding_score=0.9),
        publish_fn=lambda s: published.append(s.sha256),
    )

    assert state.history == ["write", "verify", "publish"]
    assert state.loop_count == 0
    assert state.grounding_score == 0.9
    assert published == [SHA]


def test_quality_loop_reroutes_on_high_severity_issue():
    graph = QualityLoopGraph(QualityLoopConfig(max_rewrite_loops=1))
    seen_issues_on_write: list[list[VerifyIssue]] = []
    high_issue = VerifyIssue(
        type="unsupported_claim",
        severity="high",
        sentence="The model was trained on 100T tokens.",
    )

    def write_fn(s: QualityLoopState) -> None:
        seen_issues_on_write.append(list(s.flagged_issues))

    verify_calls = 0

    def verify_fn(s: QualityLoopState) -> VerifyDocument:
        nonlocal verify_calls
        verify_calls += 1
        if verify_calls == 1:
            return _make_verify_doc(grounding_score=0.95, issues=[high_issue], status="needs_review")
        return _make_verify_doc(grounding_score=0.95, issues=[], status="ok")

    state = graph.run(SHA, write_fn=write_fn, verify_fn=verify_fn)

    assert state.history == ["write", "verify", "write", "verify", "publish"]
    assert state.loop_count == 1
    assert seen_issues_on_write == [[], [high_issue]]
    assert state.flagged_issues == []


def test_quality_loop_reroutes_on_low_grounding_score():
    graph = QualityLoopGraph(QualityLoopConfig(min_grounding_score=0.8, max_rewrite_loops=1))
    verify_calls = 0

    def verify_fn(s: QualityLoopState) -> VerifyDocument:
        nonlocal verify_calls
        verify_calls += 1
        if verify_calls == 1:
            return _make_verify_doc(grounding_score=0.6)
        return _make_verify_doc(grounding_score=0.85)

    state = graph.run(SHA, write_fn=lambda s: None, verify_fn=verify_fn)

    assert state.history == ["write", "verify", "write", "verify", "publish"]
    assert state.loop_count == 1
    assert state.grounding_score == 0.85


def test_quality_loop_respects_max_rewrite_loops_cap():
    graph = QualityLoopGraph(QualityLoopConfig(max_rewrite_loops=1))
    published: list[QualityLoopState] = []

    state = graph.run(
        SHA,
        write_fn=lambda s: None,
        verify_fn=lambda s: _make_verify_doc(grounding_score=0.4),
        publish_fn=lambda s: published.append(s),
    )

    assert state.history == ["write", "verify", "write", "verify", "publish"]
    assert state.loop_count == 1
    assert len(published) == 1


def test_quality_loop_zero_max_loops_never_rewrites():
    graph = QualityLoopGraph(QualityLoopConfig(max_rewrite_loops=0))
    state = graph.run(
        SHA,
        write_fn=lambda s: None,
        verify_fn=lambda s: _make_verify_doc(grounding_score=0.2),
    )

    assert state.history == ["write", "verify", "publish"]
    assert state.loop_count == 0


def test_build_rewrite_feedback():
    assert build_rewrite_feedback([]) == ""
    issue = VerifyIssue(type="contradicts_reel", severity="high", sentence="Uses Python 2.")
    feedback = build_rewrite_feedback([issue])
    assert "[high]" in feedback
    assert "contradicts_reel" in feedback
    assert "Uses Python 2." in feedback


def test_config_yaml_loads_quality_loop():
    cfg = load_config(Path("config.yaml"))
    assert cfg.quality_loop.min_grounding_score == 0.8
    assert cfg.quality_loop.max_rewrite_loops == 1
    assert cfg.quality_loop.reroute_on_high_severity is True
