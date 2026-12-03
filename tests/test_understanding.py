from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from reel2notes.models.understanding import ReelUnderstanding, UnderstandingDocument

VALID: dict[str, Any] = {
    "topic": "Backpropagation",
    "one_line_summary": "How neural nets learn.",
    "core_claim": "Gradients are computed backward.",
    "content_type": "explainer",
    "key_concepts": [{"name": "chain rule", "explanation_from_reel": "reel explains it"}],
    "code_snippets": [{"language": "python", "code": "loss.backward()", "what_it_does": "computes grads"}],
    "implied_prerequisites": ["calculus"],
    "difficulty_guess": "intermediate",
    "claims_to_verify": [{"claim": "faster than X", "why_suspect": "no benchmark shown"}],
    "confidence": 0.7,
    "transcript_quality": "noisy",
}


def test_valid_full_model() -> None:
    u = ReelUnderstanding.model_validate(VALID)
    assert u.content_type == "explainer"
    assert u.difficulty_guess == "intermediate"
    assert u.transcript_quality == "noisy"
    assert u.key_concepts[0].explanation_from_reel == "reel explains it"
    assert u.code_snippets[0].code == "loss.backward()"
    assert u.claims_to_verify[0].why_suspect
    assert u.confidence == 0.7


def test_required_fields_and_defaults() -> None:
    minimal = {k: VALID[k] for k in [
        "topic", "one_line_summary", "core_claim", "content_type",
        "difficulty_guess", "confidence", "transcript_quality",
    ]}
    u = ReelUnderstanding.model_validate(minimal)
    assert u.key_concepts == [] and u.code_snippets == []
    assert u.implied_prerequisites == [] and u.claims_to_verify == []


def test_content_type_enum() -> None:
    for ct in ["explainer", "tutorial", "tip", "news", "opinion", "other"]:
        assert ReelUnderstanding.model_validate(dict(VALID, content_type=ct)).content_type == ct
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate(dict(VALID, content_type="tutorial-video"))


def test_difficulty_enum() -> None:
    for d in ["beginner", "intermediate", "advanced"]:
        assert ReelUnderstanding.model_validate(dict(VALID, difficulty_guess=d)).difficulty_guess == d
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate(dict(VALID, difficulty_guess="expert"))


def test_transcript_quality_enum() -> None:
    for q in ["good", "noisy", "missing"]:
        assert ReelUnderstanding.model_validate(dict(VALID, transcript_quality=q)).transcript_quality == q
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate(dict(VALID, transcript_quality="ok"))


def test_confidence_range() -> None:
    ReelUnderstanding.model_validate(dict(VALID, confidence=0.0))
    ReelUnderstanding.model_validate(dict(VALID, confidence=1.0))
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate(dict(VALID, confidence=1.01))
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate(dict(VALID, confidence=-0.1))


def test_unclear_allowed_in_strings() -> None:
    u = ReelUnderstanding.model_validate(dict(VALID, core_claim="unclear", topic="unclear"))
    assert u.core_claim == "unclear"


def test_extra_forbidden_and_missing_rejected() -> None:
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate(dict(VALID, hallucinated=1))
    with pytest.raises(ValidationError):
        ReelUnderstanding.model_validate({k: v for k, v in VALID.items() if k != "core_claim"})


def test_schema_json_generation() -> None:
    schema = ReelUnderstanding.model_json_schema()
    assert schema["additionalProperties"] is False
    props = schema["properties"]
    assert "content_type" in props and "claims_to_verify" in props
    json.dumps(schema)  # serializable for Ollama `format`


def test_understanding_document_records_fallback() -> None:
    doc = UnderstandingDocument(
        sha256="a" * 64, source_file="r.mp4", model="qwen2.5vl:3b",
        used_transcript=True, used_ocr=True, used_images=False, used_frames_count=0,
        image_fallback_used=True, image_fallback_reason="OllamaError: boom",
        created="t", understanding=ReelUnderstanding.model_validate(VALID),
    )
    raw = doc.model_dump_json()
    back = UnderstandingDocument.model_validate_json(raw)
    assert back.image_fallback_used is True and back.used_images is False
    assert back.understanding.topic == "Backpropagation"
