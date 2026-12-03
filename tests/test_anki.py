from __future__ import annotations

from reel2notes.models.writing import BeginnerNote, DeepNote
from reel2notes.stages.anki import (
    extract_anki_cards,
    key_definitions,
    make_cloze,
    stable_id,
)

P = lambda text, source="reel": {"text": text, "source": source}  # noqa: E731

BEGINNER = {
    "definition": [P("A KV cache stores past key/values."), P("It speeds up inference.")],
    "intuition": [P("i")], "analogy": P("a", "background"), "tiny_example": P("e"),
    "why_it_matters": [P("w")], "self_check_questions": ["sc1", "sc2", "sc3"], "conflicts": [],
}
DEEP = {
    "internals": [P("i")], "formal_definition": [P("f", "background")], "edge_cases": [P("e", "background")],
    "performance": [P("p", "background")], "further_reading": ["search for: x"],
    "interview_questions": [{"question": f"iq{i}", "answer_outline": f"a{i}"} for i in range(5)], "conflicts": [],
}


def test_make_cloze_pure() -> None:
    assert make_cloze("A KV cache stores past.", "KV cache") == "A {{c1::KV cache}} stores past."
    assert make_cloze("nothing here", "zzz") is None
    assert make_cloze("", "x") is None
    # case-insensitive, preserves original casing inside cloze
    assert make_cloze("kv cache works", "KV cache") == "{{c1::kv cache}} works"


def test_key_definitions_pure() -> None:
    b = BeginnerNote.model_validate(BEGINNER)
    assert key_definitions(b) == ["A KV cache stores past key/values.", "It speeds up inference."]


def test_extract_anki_cards_three_kinds() -> None:
    b = BeginnerNote.model_validate(BEGINNER)
    d = DeepNote.model_validate(DEEP)
    cards = extract_anki_cards("KV cache", b, d)
    kinds = {c.kind for c in cards}
    assert kinds == {"self_check", "interview", "cloze"}
    # 3 self-check + 5 interview + 2 cloze (definitions)
    assert sum(1 for c in cards if c.kind == "self_check") == 3
    assert sum(1 for c in cards if c.kind == "interview") == 5
    cloze = [c for c in cards if c.kind == "cloze"]
    assert len(cloze) == 2
    assert any("{{c1::" in (c.cloze_text or "") for c in cloze)
    # interview has answer outline back
    assert any(c.kind == "interview" and c.back.startswith("a") for c in cards)


def test_stable_id_pure() -> None:
    assert stable_id("x") == stable_id("x")
    assert isinstance(stable_id("x"), int)
