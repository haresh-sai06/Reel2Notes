from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ContentType = Literal["explainer", "tutorial", "tip", "news", "opinion", "other"]
Difficulty = Literal["beginner", "intermediate", "advanced"]
TranscriptQuality = Literal["good", "noisy", "missing"]


class KeyConcept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    explanation_from_reel: str  # only what the reel actually says; "unclear" if not stated


class CodeSnippet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=1)  # best guess; "unclear" if unknown
    code: str = Field(min_length=1)  # verbatim from reel/OCR; never invented
    what_it_does: str


class ClaimToVerify(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: str = Field(min_length=1)
    why_suspect: str  # oversimplified / likely wrong / unsupported / needs checking


class ReelUnderstanding(BaseModel):
    """Schema-validated VLM output for stage `understand`."""

    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1)
    one_line_summary: str = Field(min_length=1)
    core_claim: str = Field(min_length=1)  # "unclear" if not stated
    content_type: ContentType
    key_concepts: list[KeyConcept] = Field(default_factory=list)
    code_snippets: list[CodeSnippet] = Field(default_factory=list)
    implied_prerequisites: list[str] = Field(default_factory=list)
    difficulty_guess: Difficulty
    claims_to_verify: list[ClaimToVerify] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    transcript_quality: TranscriptQuality


class UnderstandingDocument(BaseModel):
    """understanding.json for one reel."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(min_length=64, max_length=64)
    source_file: str
    model: str
    used_transcript: bool
    used_ocr: bool
    used_images: bool
    used_frames_count: int = Field(ge=0)
    image_fallback_used: bool = False
    image_fallback_reason: str | None = None
    created: str
    understanding: ReelUnderstanding
