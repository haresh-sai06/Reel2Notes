from __future__ import annotations

import hashlib
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reel2notes.config import AppConfig
from reel2notes.models.job import Stage, Video
from reel2notes.models.transcript import Segment, Transcript
from reel2notes.stages.common import free_gpu_memory, write_json_atomic
from reel2notes.stages.pipeline import (
    ProcessOutcome,
    StageContext,
    register_processor,
)

_HASH_CHUNK = 1024 * 1024


class AudioExtractionError(RuntimeError):
    """ffmpeg failed to extract audio."""


def sha256_file(path: Path, chunk_size: int = _HASH_CHUNK) -> str:
    """Streaming SHA-256 of a file's bytes."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def discover_videos(inbox: Path, extensions: list[str]) -> list[Path]:
    """Top-level video files in `inbox`, sorted by name."""
    inbox = Path(inbox)
    if not inbox.exists():
        return []
    exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions}
    return sorted(p for p in inbox.iterdir() if p.is_file() and p.suffix.lower() in exts)


def build_ffmpeg_command(
    ffmpeg_binary: str, source: Path, dest: Path, sample_rate: int, channels: int
) -> list[str]:
    """ffmpeg args: extract 16 kHz mono PCM wav (or configured rate/channels)."""
    return [
        ffmpeg_binary,
        "-y",
        "-i",
        str(source),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ac",
        str(channels),
        "-ar",
        str(sample_rate),
        str(dest),
    ]


def extract_audio(
    ffmpeg_binary: str, source: Path, dest: Path, sample_rate: int, channels: int
) -> None:
    """Extract audio from `source` to `dest` wav via ffmpeg."""
    cmd = build_ffmpeg_command(ffmpeg_binary, source, dest, sample_rate, channels)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise AudioExtractionError(f"failed to run ffmpeg binary {ffmpeg_binary!r}: {exc}") from exc
    if proc.returncode != 0:
        raise AudioExtractionError(
            f"ffmpeg exited {proc.returncode} for {source}: {proc.stderr.strip()[-2000:]}"
        )
    if not Path(dest).exists() or Path(dest).stat().st_size == 0:
        raise AudioExtractionError(f"ffmpeg produced no audio output at {dest}")


def load_whisper(cfg: AppConfig) -> Any:
    """Lazily import and construct faster-whisper WhisperModel."""
    from faster_whisper import WhisperModel  # lazy: heavy optional import

    return WhisperModel(
        cfg.whisper.model_size,
        device=cfg.whisper.device,
        compute_type=cfg.whisper.compute_type,
    )


def unload_whisper(model: Any, logger: object) -> None:
    """Release the Whisper model; best-effort CTranslate2 unload + gc."""
    if model is None:
        return
    try:
        inner = getattr(model, "model", None)
        unload = getattr(inner, "unload_model", None)
        if callable(unload):
            unload()
    except Exception as exc:  # noqa: BLE001 - cleanup must never crash
        warning = getattr(logger, "warning", None)
        if callable(warning):
            warning("whisper_unload_failed", error=str(exc))
    free_gpu_memory(logger)


def run_whisper(
    model: Any, audio_path: Path, beam_size: int, language: str | None, *, task: str = "transcribe"
) -> tuple[list[Segment], str | None, float | None]:
    """Transcribe; collect segments with timestamps, language, duration.

    `task="translate"` → translate-to-English output; `language=None` → auto-detect.
    Detected language still recorded. No-speech/music -> empty segments.
    """
    segments_iter, info = model.transcribe(
        str(audio_path), beam_size=beam_size, language=language, task=task
    )
    segments: list[Segment] = []
    for idx, seg in enumerate(segments_iter):
        segments.append(
            Segment(index=idx, start=float(seg.start), end=float(seg.end), text=seg.text.strip())
        )
    detected_language = getattr(info, "language", None)
    duration = getattr(info, "duration", None)
    return segments, detected_language, (float(duration) if duration is not None else None)


def _load_cached_transcript(path: Path) -> Transcript | None:
    if not path.exists():
        return None
    try:
        return Transcript.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - corrupt cache -> re-transcribe
        return None


@dataclass
class TranscribeProcessor:
    """Stage `transcribe`. Same per-video behavior + caching as Phase 1."""

    stage: Stage = Stage.TRANSCRIBE
    requires: tuple[Stage, ...] | None = None

    def setup(self, ctx: StageContext) -> None:
        # one GPU model at a time; loaded once for the whole batch
        ctx.resources["whisper"] = load_whisper(ctx.cfg)

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha256 = video.sha256
        video_path = Path(video.path)
        cache_dir = cfg.paths.cache / sha256
        transcript_path = cache_dir / "transcript.json"

        cached = _load_cached_transcript(transcript_path)
        if cached is not None:
            return ProcessOutcome(skipped=True)  # output cached on disk keyed by sha256

        if not video_path.exists():
            raise FileNotFoundError(f"video file not found: {video_path}")

        cache_dir.mkdir(parents=True, exist_ok=True)
        audio_path = cache_dir / "audio.wav"
        if not audio_path.exists() or audio_path.stat().st_size == 0:
            extract_audio(
                cfg.ffmpeg.binary,
                video_path,
                audio_path,
                cfg.ffmpeg.audio_sample_rate,
                cfg.ffmpeg.audio_channels,
            )

        segments, language, duration = run_whisper(
            ctx.resources["whisper"], audio_path, cfg.whisper.beam_size, cfg.whisper.language,
            task=("translate" if cfg.whisper.translate_to_english else "transcribe"),
        )
        transcript = Transcript(
            sha256=sha256,
            source_file=video_path.name,
            language=language,
            duration_seconds=duration,
            model_size=cfg.whisper.model_size,
            compute_type=cfg.whisper.compute_type,
            created=datetime.now(timezone.utc).isoformat(),
            segments=segments,
        )
        write_json_atomic(transcript_path, transcript.model_dump_json(indent=2))
        # Re-read from disk to prove what was persisted validates.
        Transcript.model_validate_json(transcript_path.read_text(encoding="utf-8"))
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        model = ctx.resources.pop("whisper", None)
        unload_whisper(model, ctx.logger)  # free GPU before next stage


register_processor(TranscribeProcessor())
