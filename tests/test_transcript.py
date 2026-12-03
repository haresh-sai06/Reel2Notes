from __future__ import annotations

import json

import pytest

from reel2notes.models.transcript import Segment, Transcript

SHA = "0" * 64


def _transcript() -> Transcript:
    return Transcript(
        sha256=SHA,
        source_file="reel.mp4",
        language="en",
        duration_seconds=12.5,
        model_size="small",
        compute_type="float16",
        created="2026-01-01T00:00:00+00:00",
        segments=[
            Segment(index=0, start=0.0, end=1.5, text=" hello "),
            Segment(index=1, start=1.5, end=3.0, text="world"),
        ],
    )


def test_json_round_trip() -> None:
    t = _transcript()
    raw = t.model_dump_json(indent=2)
    again = Transcript.model_validate_json(raw)
    assert again == t
    # persisted shape is plain JSON
    json.loads(raw)


def test_full_text_joins_segments() -> None:
    assert _transcript().full_text == "hello world"


def test_invalid_sha256_rejected() -> None:
    with pytest.raises(ValueError):
        Transcript(
            sha256="short",
            source_file="x.mp4",
            model_size="small",
            compute_type="float16",
            created="now",
            segments=[],
        )


def test_negative_timestamps_rejected() -> None:
    with pytest.raises(ValueError):
        Segment(index=0, start=-1.0, end=1.0, text="x")


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValueError):
        Segment(index=0, start=0.0, end=1.0, text="x", speaker="?")  # type: ignore[call-arg]
