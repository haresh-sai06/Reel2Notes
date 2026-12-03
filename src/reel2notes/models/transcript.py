from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Segment(BaseModel):
    """One transcribed segment with timestamps (seconds)."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)
    text: str


class Transcript(BaseModel):
    """Cached transcript for one reel, keyed by video SHA-256."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(min_length=64, max_length=64)
    source_file: str = Field(min_length=1)
    language: str | None = None
    duration_seconds: float | None = None
    model_size: str = Field(min_length=1)
    compute_type: str = Field(min_length=1)
    created: str = Field(min_length=1)
    segments: list[Segment]

    @property
    def full_text(self) -> str:
        return " ".join(seg.text.strip() for seg in self.segments if seg.text.strip())
