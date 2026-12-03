from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StudyNote(BaseModel):
    """Schema-validated LLM output for the `write` stage.

    Factual claims (summary, key_points, example when example_from_reel is true)
    must be supported by the reel transcript. Anything the model adds from
    background knowledge must go in `background_knowledge`, never mixed in.
    """

    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1, description="Concise topic/title of the reel")
    summary: str = Field(min_length=1, description="Short summary using only content from the reel")
    key_points: list[str] = Field(min_length=1, description="Key points made in the reel; no invented facts")
    example: str = Field(min_length=1, description="One example; set example_from_reel accordingly")
    example_from_reel: bool = Field(description="True if the example is taken from the reel, false if constructed")
    background_knowledge: list[str] = Field(
        default_factory=list,
        description="Background knowledge added by the model, not stated in the reel; empty if none",
    )


class NoteFrontmatter(BaseModel):
    """Obsidian-compatible YAML frontmatter for the generated note."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    sha256: str = Field(min_length=64, max_length=64)
    created: str = Field(min_length=1)
    status: Literal["draft"] = "draft"
    prompt_versions: dict[str, str] = Field(default_factory=dict)  # sha256 of each prompt file
