from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator


class PathsConfig(BaseModel):
    inbox: Path
    cache: Path
    vault: Path
    database: Path


class WhisperConfig(BaseModel):
    model_size: str = Field(min_length=1)
    compute_type: str = Field(min_length=1)
    device: str = Field(default="auto", min_length=1)
    language: str | None = None  # null = auto-detect; e.g. "en","hi","ta",... 
    translate_to_english: bool = Field(default=False)  # Whisper task="translate"
    beam_size: int = Field(default=5, ge=1)


class OllamaConfig(BaseModel):
    base_url: str = Field(min_length=1)
    writer_model: str = Field(min_length=1)
    understanding_model: str = Field(default="qwen2.5vl:3b", min_length=1)  # local VLM; e.g. 3B/4B vision
    embedding_model: str = Field(default="nomic-embed-text", min_length=1)  # local embedding model
    resolve_model: str = Field(default="qwen2.5:7b-instruct", min_length=1)  # LLM for canonical/decision/prereqs
    verify_model: str = Field(default="qwen2.5:7b-instruct", min_length=1)  # fresh-context verifier
    request_timeout_seconds: float = Field(default=300.0, gt=0)
    keep_alive: str | int = "5m"
    unload_keep_alive: int = 0


class LLMConfig(BaseModel):
    max_retries: int = Field(default=2, ge=0)
    temperature: float = Field(default=0.1, ge=0.0)
    backend: Literal["local", "api"] = "local"
    api_model: str = Field(default="gemini-2.5-flash")
    api_embedding_model: str = Field(default="gemini-embedding-001")
    api_base_url: str = Field(default="https://generativelanguage.googleapis.com/v1beta/openai")
    api_key_env: str = Field(default="REEL2NOTES_API_KEY")


class FFmpegConfig(BaseModel):
    binary: str = Field(default="ffmpeg", min_length=1)
    audio_sample_rate: int = Field(default=16000, gt=0)
    audio_channels: int = Field(default=1, gt=0)


class FramesConfig(BaseModel):
    scene_threshold: float = Field(default=0.4, ge=0.0, le=1.0)
    max_frames: int = Field(default=12, ge=1)
    phash_threshold: int = Field(default=5, ge=0, le=64)  # hamming; lower = stricter dedup
    jpeg_quality: int = Field(default=2, ge=1, le=31)  # ffmpeg -q:v; lower = better
    max_long_edge: int = Field(default=1024, ge=1)


class RetentionConfig(BaseModel):
    max_age_days: float = Field(default=30.0, ge=0.0)
    delete_processed_videos: bool = True
    delete_old_caches: bool = True


class WriteConfig(BaseModel):
    deep_level_backend: Literal["local", "api"] = "local"
    single_deep_only: bool = False  # when True, generate only the enriched Deep pass
    api_model: str = Field(default="", min_length=0)  # API model name (config; never hardcoded)
    api_base_url: str = Field(default="https://api.openai.com/v1", min_length=0)
    api_key_env: str = Field(default="REEL2NOTES_API_KEY", min_length=0)  # secret read from env; never hardcoded


class QualityLoopConfig(BaseModel):
    min_grounding_score: float = Field(default=0.8, ge=0.0, le=1.0)
    max_rewrite_loops: int = Field(default=1, ge=0)
    reroute_on_high_severity: bool = True


class ResolveConfig(BaseModel):
    cosine_threshold: float = Field(default=0.82, ge=-1.0, le=1.0)  # candidate threshold
    top_k: int = Field(default=5, ge=1)  # candidates considered
    max_secondary: int = Field(default=3, ge=0, le=3)  # up to 3 secondary concepts
    max_prerequisites: int = Field(default=6, ge=1, le=6)  # ordered max 6
    concepts_dir: Path = Field(default=Path("data/concepts"))  # flat numpy index


class UnderstandConfig(BaseModel):
    max_frames: int = Field(default=6, ge=1)  # up to N frames sent to the VLM


class OCRConfig(BaseModel):
    engine: str = Field(default="paddleocr", min_length=1)  # paddleocr | rapidocr
    fallback_engine: str = Field(default="rapidocr", min_length=0)
    device: str = Field(default="cpu", min_length=1)  # cpu | gpu; prefer cpu when GPU memory contested
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    language: str = Field(default="en", min_length=1)


class StagesConfig(BaseModel):
    max_attempts: int = Field(default=3, ge=1)  # stage retries: failed re-selected while attempts < max_attempts
    base_backoff_seconds: float = Field(default=1.0, ge=0.0)
    backoff_cap_seconds: float = Field(default=30.0, ge=0.0)
    watch_interval_seconds: float = Field(default=30.0, gt=0.0)


class AppConfig(BaseModel):
    paths: PathsConfig
    whisper: WhisperConfig
    ollama: OllamaConfig
    llm: LLMConfig = Field(default_factory=LLMConfig)
    ffmpeg: FFmpegConfig = Field(default_factory=FFmpegConfig)
    frames: FramesConfig = Field(default_factory=FramesConfig)
    ocr: OCRConfig = Field(default_factory=OCRConfig)
    understand: UnderstandConfig = Field(default_factory=UnderstandConfig)
    resolve: ResolveConfig = Field(default_factory=ResolveConfig)
    write: WriteConfig = Field(default_factory=WriteConfig)
    quality_loop: QualityLoopConfig = Field(default_factory=QualityLoopConfig)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)
    stages: StagesConfig = Field(default_factory=StagesConfig)
    video_extensions: list[str] = Field(
        default_factory=lambda: [".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"]
    )

    @field_validator("video_extensions")
    @classmethod
    def _normalize_extensions(cls, value: list[str]) -> list[str]:
        return sorted({ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in value})


def load_config(path: Path) -> AppConfig:
    """Load and validate config.yaml. Raises ValueError/pydantic.ValidationError.

    Environment overrides (Phase 10 containerization): `REEL2NOTES_<SECTION>_<KEY>`
    (e.g. REEL2NOTES_OLLAMA_BASE_URL, REEL2NOTES_PATHS_DATABASE, REEL2NOTES_LLM_MAX_RETRIES,
    REEL2NOTES_WHISPER_MODEL_SIZE) or `REEL2NOTES_<TOP_LEVEL_KEY>`. Values parsed as YAML scalars.
    """
    raw: Any = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"config file {path} must contain a YAML mapping")
    raw = _apply_env_overrides(raw)
    return AppConfig.model_validate(raw)


def _apply_env_overrides(raw: dict[str, Any], environ: dict[str, str] | None = None) -> dict[str, Any]:
    import os

    env = os.environ if environ is None else environ
    prefix = "REEL2NOTES_"
    for key, value in env.items():
        if not key.startswith(prefix):
            continue
        rest = key[len(prefix):]
        if not rest:
            continue
        parsed = yaml.safe_load(value)
        section, _, subkey = rest.partition("_")
        section_l = section.lower()
        subkey_l = subkey.lower()
        rest_l = rest.lower()
        if section_l in raw and isinstance(raw[section_l], dict) and subkey_l:
            raw[section_l][subkey_l] = parsed
        elif rest_l in raw:
            raw[rest_l] = parsed
        else:
            # create nested section.key
            if section_l in raw and isinstance(raw[section_l], dict):
                raw[section_l][subkey_l] = parsed
            else:
                raw[rest_l] = parsed
    return raw
