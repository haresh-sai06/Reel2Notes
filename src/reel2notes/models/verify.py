from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

IssueType = Literal["unsupported_claim", "contradicts_reel", "likely_factual_error", "missing_important_point"]
Severity = Literal["low", "medium", "high"]
VerifyStatus = Literal["ok", "needs_review"]


class VerifyIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: IssueType
    severity: Severity
    sentence: str = Field(min_length=1)  # exact sentence from the note


class VerifyOutput(BaseModel):
    """Schema-validated verifier output: list of issues."""

    model_config = ConfigDict(extra="forbid")

    issues: list[VerifyIssue] = Field(default_factory=list)


class VerifyDocument(BaseModel):
    """verify.json for one reel."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(min_length=64, max_length=64)
    model: str
    issues: list[VerifyIssue]
    grounding_score: float = Field(ge=0.0, le=1.0)
    reel_sentence_count: int = Field(ge=0)
    confirmed_reel_sentences: int = Field(ge=0)
    status: VerifyStatus
    created: str
