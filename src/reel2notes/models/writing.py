from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SourceTag = Literal["reel", "background"]
ConceptLevel = Literal["beginner", "intermediate", "deep"]


class TaggedParagraph(BaseModel):
    """A paragraph tagged with its source. Rendered `[reel]` / `[background]`."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    source: SourceTag


class WorkingCode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=1)
    code: str = Field(min_length=1)  # verbatim from reel/OCR or clearly model-added; never invented
    what_it_does: str
    source: SourceTag = "background"


class Conflict(BaseModel):
    """Disagreement between existing note and newly added information."""

    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1)
    existing: str
    incoming: str
    resolution_note: str = ""


class InterviewQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)
    answer_outline: str = Field(min_length=1)


class BeginnerNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: list[TaggedParagraph]  # plain-language
    intuition: list[TaggedParagraph]
    analogy: TaggedParagraph  # one analogy
    tiny_example: TaggedParagraph
    why_it_matters: list[TaggedParagraph]
    self_check_questions: list[str] = Field(min_length=3, max_length=3)  # exactly 3
    conflicts: list[Conflict] = Field(default_factory=list)


class IntermediateNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    how_it_works: list[TaggedParagraph]  # ordered steps
    trade_offs: list[TaggedParagraph]
    working_code: list[WorkingCode]
    common_mistakes: list[TaggedParagraph]
    when_not_to_use: list[TaggedParagraph]
    conflicts: list[Conflict] = Field(default_factory=list)


class DeepNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    internals: list[TaggedParagraph]
    formal_definition: list[TaggedParagraph]  # formal definition or math
    edge_cases: list[TaggedParagraph]  # edge cases + failure modes
    performance: list[TaggedParagraph]  # performance or complexity
    further_reading: list[str]  # only named when certain exists; else "search for: <terms>"
    interview_questions: list[InterviewQuestion] = Field(min_length=5, max_length=5)  # exactly 5
    conflicts: list[Conflict] = Field(default_factory=list)


class ThreeLevelNote(BaseModel):
    """Rendered Obsidian note combining the three passes."""

    model_config = ConfigDict(extra="forbid")

    title: str
    beginner: BeginnerNote
    intermediate: IntermediateNote
    deep: DeepNote
