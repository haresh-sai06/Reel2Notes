from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ConceptDecisionKind = Literal["same", "related", "new"]
ResolutionAction = Literal["create", "merge", "link_only"]


class Concept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    summary: str = ""  # one-line summary; "" if none
    origin: Literal["primary", "secondary"] = "secondary"
    canonical_title: str | None = None  # set by LLM for the primary concept


class ConceptSet(BaseModel):
    """Primary + up to 3 secondary concepts for a reel."""

    model_config = ConfigDict(extra="forbid")

    primary: Concept
    secondary: list[Concept] = Field(default_factory=list, max_length=3)


class CanonicalTitle(BaseModel):
    """Schema-validated LLM output for canonical normalization."""

    model_config = ConfigDict(extra="forbid")

    canonical_title: str = Field(min_length=1)


class ConceptDecision(BaseModel):
    """Schema-validated LLM output: same | related | new + one-line reason."""

    model_config = ConfigDict(extra="forbid")

    decision: ConceptDecisionKind
    reason: str = Field(min_length=1)
    target_note: str | None = None  # existing note name if same/related


class Prerequisite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    why: str = Field(min_length=1)
    exists_in_vault: bool = False


class ResolutionOutput(ConceptDecision):
    """Schema-validated LLM output: ConceptDecision + ordered prerequisites."""

    prerequisites: list[Prerequisite] = Field(default_factory=list, max_length=6)


class ResolutionDocument(BaseModel):
    """resolution.json for one reel."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(min_length=64, max_length=64)
    source_file: str
    primary_concept: str
    canonical_title: str
    secondary_concepts: list[str] = Field(default_factory=list)
    action: ResolutionAction
    target_note: str | None = None
    related_notes: list[str] = Field(default_factory=list)
    prerequisites: list[Prerequisite] = Field(default_factory=list, max_length=6)
    matched_existing: str | None = None  # candidate the decision matched, if any
    similarity: float | None = None  # cosine of best candidate
    model: str
    embedding_model: str
    created: str
