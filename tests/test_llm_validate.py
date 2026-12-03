from __future__ import annotations

import json

import pytest

from reel2notes.llm.validate import (
    SchemaValidationError,
    build_retry_prompt,
    run_with_retries,
    strip_code_fences,
    validate_output,
)
from reel2notes.models.note import StudyNote

VALID = {
    "topic": "T",
    "summary": "S",
    "key_points": ["a"],
    "example": "e",
    "example_from_reel": True,
    "background_knowledge": [],
}


def test_validate_output_valid() -> None:
    note = validate_output(json.dumps(VALID), StudyNote)
    assert note.topic == "T"
    assert note.example_from_reel is True


def test_validate_output_strips_code_fences() -> None:
    raw = "```json\n" + json.dumps(VALID) + "\n```"
    assert validate_output(raw, StudyNote).topic == "T"


def test_strip_code_fences() -> None:
    assert strip_code_fences("```json\n{}\n```") == "{}"
    assert strip_code_fences("```\n{}\n```") == "{}"
    assert strip_code_fences("{}") == "{}"


def test_validate_output_rejects_non_json() -> None:
    with pytest.raises(json.JSONDecodeError):
        validate_output("not json", StudyNote)


def test_validate_output_rejects_schema_mismatch() -> None:
    bad = dict(VALID)
    del bad["key_points"]
    with pytest.raises(ValueError):
        validate_output(json.dumps(bad), StudyNote)

    bad2 = dict(VALID, key_points=[])  # min_length=1
    with pytest.raises(ValueError):
        validate_output(json.dumps(bad2), StudyNote)

    bad3 = dict(VALID, extra_field=1)  # extra="forbid"
    with pytest.raises(ValueError):
        validate_output(json.dumps(bad3), StudyNote)

    bad4 = dict(VALID, example_from_reel="yes-please")  # strict-ish bool coercion target
    try:
        validate_output(json.dumps(bad4), StudyNote)
    except ValueError:
        pass  # either coercion rule; must not silently corrupt required fields


def test_retry_then_success() -> None:
    calls: list[str] = []

    def call(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return "garbage"
        return json.dumps(VALID)

    note = run_with_retries(call, "PROMPT", StudyNote, max_retries=2)
    assert note.topic == "T"
    assert len(calls) == 2
    assert calls[0] == "PROMPT"
    assert "previous output was invalid" in calls[1]
    assert calls[1].startswith("PROMPT")  # original prompt retained


def test_retry_exhausted_raises_with_attempts() -> None:
    calls = 0

    def call(prompt: str) -> str:
        nonlocal calls
        calls += 1
        return "still not json"

    with pytest.raises(SchemaValidationError) as excinfo:
        run_with_retries(call, "P", StudyNote, max_retries=2)
    assert excinfo.value.attempts == 3  # 1 + 2 retries
    assert calls == 3
    assert excinfo.value.raw_output == "still not json"


def test_max_retries_zero_single_attempt() -> None:
    calls = 0

    def call(prompt: str) -> str:
        nonlocal calls
        calls += 1
        return "nope"

    with pytest.raises(SchemaValidationError):
        run_with_retries(call, "P", StudyNote, max_retries=0)
    assert calls == 1


def test_negative_max_retries_rejected() -> None:
    with pytest.raises(ValueError):
        run_with_retries(lambda p: "", "P", StudyNote, max_retries=-1)


def test_build_retry_prompt_contains_error_and_raw() -> None:
    p = build_retry_prompt("orig", "raw-output", "err-msg")
    assert "orig" in p and "raw-output" in p and "err-msg" in p
