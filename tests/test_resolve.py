from __future__ import annotations

import json
from pathlib import Path

from reel2notes.models.resolution import Concept, Prerequisite
from reel2notes.models.understanding import ReelUnderstanding
from reel2notes.stages.concept_index import ConceptMatch
from reel2notes.stages.resolve import (
    action_for_decision,
    canonicalize_title,
    concept_embedding_text,
    decide_concept,
    extract_concepts,
    mark_prereqs_in_vault,
    order_prerequisites,
    scan_vault_names,
)

VALID_U = {
    "topic": "Caching", "one_line_summary": "speed up LLM inference", "core_claim": "c",
    "content_type": "explainer",
    "key_concepts": [
        {"name": "KV cache", "explanation_from_reel": "stores past key/values"},
        {"name": "attention", "explanation_from_reel": "focuses tokens"},
        {"name": "softmax", "explanation_from_reel": "normalizes scores"},
        {"name": "prompt", "explanation_from_reel": "input text"},
        {"name": "token", "explanation_from_reel": "unit"},
    ],
    "code_snippets": [], "implied_prerequisites": ["transformers"],
    "difficulty_guess": "intermediate", "claims_to_verify": [], "confidence": 0.8,
    "transcript_quality": "good",
}


def test_extract_concepts_primary_and_max3_secondary() -> None:
    u = ReelUnderstanding.model_validate(VALID_U)
    cs = extract_concepts(u, max_secondary=3)
    assert cs.primary.name == "KV cache" and cs.primary.origin == "primary"
    assert len(cs.secondary) == 3  # up to 3
    assert [c.name for c in cs.secondary] == ["attention", "softmax", "prompt"]  # not 'token'
    assert all(c.origin == "secondary" for c in cs.secondary)


def test_extract_concepts_falls_back_to_topic() -> None:
    u = ReelUnderstanding.model_validate({**VALID_U, "key_concepts": []})
    cs = extract_concepts(u)
    assert cs.primary.name == "Caching" and cs.primary.summary == "speed up LLM inference"
    assert cs.secondary == []


def test_concept_embedding_text_pure() -> None:
    assert concept_embedding_text("KV cache", "stores past") == "KV cache\nstores past"
    assert concept_embedding_text("  X  ", "") == "X"


def test_action_for_decision_pure() -> None:
    assert action_for_decision("same") == "merge"
    assert action_for_decision("related") == "link_only"
    assert action_for_decision("new") == "create"
    assert action_for_decision("???") == "create"  # safe default


def test_order_prerequisites_max6_ordered() -> None:
    ps = [Prerequisite(name=f"p{i}", why="w", exists_in_vault=False) for i in range(10)]
    out = order_prerequisites(ps, 6)
    assert len(out) == 6 and [p.name for p in out] == [f"p{i}" for i in range(6)]  # order kept


def test_mark_prereqs_in_vault() -> None:
    ps = [
        Prerequisite(name="KV cache", why="w"),
        Prerequisite(name="kv-cache", why="w"),  # slug match
        Prerequisite(name="nonexistent thing", why="w"),
    ]
    out = mark_prereqs_in_vault(ps, vault_names={"kv-cache", "CAP Theorem"}, known_concepts=set())
    assert out[0].exists_in_vault is True  # case-insensitive
    assert out[1].exists_in_vault is True  # slug match
    assert out[2].exists_in_vault is False


def test_scan_vault_names(tmp_path: Path) -> None:
    (tmp_path / "kv-cache.md").write_text(
        "---\ntitle: KV Cache\ntags: []\n---\n# body\n", encoding="utf-8"
    )
    (tmp_path / "plain.md").write_text("no frontmatter", encoding="utf-8")
    names = scan_vault_names(tmp_path)
    assert "kv-cache" in names and "KV Cache" in names and "plain" in names


# ---------- fake-embedding / fake-LLM decision flow ----------

class _FakeClient:
    def __init__(self, payload: object, canonical: str = "KV cache") -> None:
        self.payload = payload
        self.canonical = canonical
        self.calls = 0

    def chat(self, model: str, messages: list[dict], **kw: object) -> str:
        self.calls += 1
        # canonical request vs decision request: inspect system prompt
        sys = messages[0]["content"]
        if "canonical title" in sys.lower() or "canonical_title" in sys:
            return json.dumps({"canonical_title": self.canonical})
        return json.dumps(self.payload)


def test_canonicalize_title_schema_validated_retry() -> None:
    class Retry:
        def __init__(self) -> None:
            self.n = 0

        def chat(self, model: str, messages: list[dict], **kw: object) -> str:
            self.n += 1
            if self.n == 1:
                return "not json"
            return json.dumps({"canonical_title": "CAP theorem"})

    c = Retry()
    title = canonicalize_title(c, "m", "cap", "consistency", max_retries=2, temperature=0.1, keep_alive="5m")  # type: ignore[arg-type]
    assert title == "CAP theorem" and c.n == 2


def test_decide_concept_flow_same_related_new() -> None:
    candidates = [ConceptMatch(concept_id=0, canonical_title="KV cache", source_note="kv-cache", source_sha256="x", similarity=0.91)]

    for kind, action in [("same", "merge"), ("related", "link_only"), ("new", "create")]:
        fake = _FakeClient({
            "decision": kind, "reason": "because", "target_note": "kv-cache",
            "prerequisites": [{"name": "attention", "why": "needed first"}],
        })
        out = decide_concept(
            fake, "m", "KV cache", "stores past", candidates, vault_names={"kv-cache"},
            known_concepts=set(), max_retries=2, temperature=0.1, keep_alive="5m", max_prerequisites=6,  # type: ignore[arg-type]
        )
        assert out.decision == kind and out.reason == "because"
        assert action_for_decision(out.decision) == action
        assert len(out.prerequisites) == 1 and out.prerequisites[0].name == "attention"
        # `attention` not in vault -> exists_in_vault False
        assert out.prerequisites[0].exists_in_vault is False


def test_decide_concept_no_candidates() -> None:
    fake = _FakeClient({"decision": "new", "reason": "nothing similar", "target_note": None, "prerequisites": []})
    out = decide_concept(
        fake, "m", "New Thing", "s", [], vault_names=set(), known_concepts=set(),  # type: ignore[arg-type]
        max_retries=2, temperature=0.1, keep_alive="5m", max_prerequisites=6,
    )
    assert out.decision == "new" and action_for_decision(out.decision) == "create"
    assert out.prerequisites == []


def test_decide_concept_prereq_marked_exists() -> None:
    fake = _FakeClient({
        "decision": "new", "reason": "r",
        "prerequisites": [{"name": "attention", "why": "w"}, {"name": "KV cache", "why": "w"}],
    })
    out = decide_concept(
        fake, "m", "X", "s", [], vault_names={"attention"}, known_concepts=set(),  # type: ignore[arg-type]
        max_retries=2, temperature=0.1, keep_alive="5m", max_prerequisites=6,
    )
    by_name = {p.name: p.exists_in_vault for p in out.prerequisites}
    assert by_name["attention"] is True and by_name["KV cache"] is False


def test_concept_models() -> None:
    c = Concept(name="x", summary="y", origin="primary")
    assert c.canonical_title is None
