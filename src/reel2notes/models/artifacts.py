from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class FrameInfo(BaseModel):
    """One kept frame."""

    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    timestamp_seconds: float = Field(ge=0.0)
    file: str = Field(min_length=1)  # filename within the frames directory
    phash: int = Field(ge=0)  # 64-bit average hash


class FramesDocument(BaseModel):
    """frames.json for one reel."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(min_length=64, max_length=64)
    video: str
    duration_seconds: float | None = None
    scene_threshold: float
    max_frames: int = Field(ge=1)
    phash_threshold: int = Field(ge=0)
    max_long_edge: int = Field(ge=1)
    created: str
    frames: list[FrameInfo]


class OcrBlock(BaseModel):
    """One OCR text block."""

    model_config = ConfigDict(extra="forbid")

    text: str  # line breaks + indentation preserved
    confidence: float = Field(ge=0.0, le=1.0)
    bbox: list[list[float]] = Field(default_factory=list)
    likely_code: bool = False


class FrameOcr(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frame_index: int = Field(ge=0)
    frame_file: str
    timestamp_seconds: float = Field(ge=0.0)
    blocks: list[OcrBlock]


class OcrDocument(BaseModel):
    """ocr.json for one reel."""

    model_config = ConfigDict(extra="forbid")

    sha256: str = Field(min_length=64, max_length=64)
    engine: str
    min_confidence: float
    created: str
    frames: list[FrameOcr]
    merged_text: str  # repeats across frames merged; first occurrence kept
