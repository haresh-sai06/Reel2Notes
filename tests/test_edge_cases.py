from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, get_stage_run
from reel2notes.models.job import JobStatus, Stage
from reel2notes.stages.frames import candidate_times
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.transcribe import TranscribeProcessor  # noqa: F401

SHA = "a" * 64
SHA2 = "b" * 64


def _cfg(tmp_path: Path, translate: bool = False, language: str | None = None) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "i"), "cache": str(tmp_path / "c"),
                      "vault": str(tmp_path / "v"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16",
                        "translate_to_english": translate, "language": language},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
        }
    )


class _SilentWhisper:
    """No-speech / music-only: returns no segments."""

    def __init__(self, language: str = "en") -> None:
        self.language = language
        self.last_task = None
        self.calls = 0

    def transcribe(self, audio: str, beam_size: int, language, task: str = "transcribe"):
        self.calls += 1
        self.last_task = task
        self.last_language_arg = language
        return iter([]), SimpleNamespace(language=self.language, duration=1.0)


class _CorruptWhisper:
    def transcribe(self, audio: str, beam_size: int, language, task: str = "transcribe"):
        raise RuntimeError("moov atom not found")  # corrupt video


def _logger() -> SimpleNamespace:
    return SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)


def _video(cfg: AppConfig, sha: str, name: str, conn: sqlite3.Connection, tmp_path: Path) -> None:
    p = tmp_path / name
    p.write_bytes(b"data")
    add_video(conn, sha, str(p))


def test_corrupt_video_marks_failed_batch_continues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    conn = connect(cfg.paths.database)
    _video(cfg, SHA, "corrupt.mp4", conn, tmp_path)
    _video(cfg, SHA2, "ok.mp4", conn, tmp_path)

    def fake_extract(binary, source, dest, rate, channels):
        if source.name == "corrupt.mp4":
            raise RuntimeError("ffmpeg exited 1: moov atom not found")
        dest.write_bytes(b"RIFFwav")

    monkeypatch.setattr("reel2notes.stages.transcribe.extract_audio", fake_extract)
    monkeypatch.setattr("reel2notes.stages.transcribe.load_whisper", lambda cfg: _SilentWhisper())

    result = run_stage(Stage.TRANSCRIBE, cfg, conn, _logger(), sleep=lambda s: None)
    # stage-level retry (attempts<3) retries the corrupt reel; other reels still process; ends failed
    assert result.failed >= 1 and result.processed == 1
    failed = get_stage_run(conn, SHA, Stage.TRANSCRIBE)
    assert failed.status == JobStatus.FAILED and failed.attempts == 3  # type: ignore[union-attr]
    assert "moov atom not found" in failed.error  # type: ignore[union-attr]
    assert get_stage_run(conn, SHA2, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]


def test_no_speech_music_only_empty_transcript(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path)
    conn = connect(cfg.paths.database)
    _video(cfg, SHA, "music.mp4", conn, tmp_path)
    monkeypatch.setattr("reel2notes.stages.transcribe.extract_audio", lambda *a, **k: Path(a[2]).write_bytes(b"w"))
    monkeypatch.setattr("reel2notes.stages.transcribe.load_whisper", lambda cfg: _SilentWhisper())

    result = run_stage(Stage.TRANSCRIBE, cfg, conn, _logger(), sleep=lambda s: None)
    assert result.processed == 1 and result.failed == 0  # no speech is not a failure
    t = json.loads((cfg.paths.cache / SHA / "transcript.json").read_text(encoding="utf-8"))
    assert t["segments"] == []  # empty; downstream handles transcript_quality=missing


def test_mixed_language_detection_and_optional_translate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Hinglish / Tanglish: whisper language auto-detect recorded; translate optional
    for lang in ("hi", "ta", "en"):
        cfg = _cfg(tmp_path, translate=True)
        conn = connect(cfg.paths.database / f"{lang}.db")  # type: ignore[operator]
        sha = {"hi": SHA, "ta": SHA2, "en": "c" * 64}[lang]
        _video(cfg, sha, f"{lang}.mp4", conn, tmp_path)
        fake = _SilentWhisper(language=lang)
        monkeypatch.setattr("reel2notes.stages.transcribe.extract_audio", lambda *a, **k: Path(a[2]).write_bytes(b"w"))
        monkeypatch.setattr("reel2notes.stages.transcribe.load_whisper", lambda cfg: fake)
        run_stage(Stage.TRANSCRIBE, cfg, conn, _logger(), sleep=lambda s: None)
        assert fake.last_task == "translate"  # translate_to_english -> task=translate
        assert fake.last_language_arg is None  # language not forced; auto-detect
        t = json.loads((cfg.paths.cache / sha / "transcript.json").read_text(encoding="utf-8"))
        assert t["language"] == lang  # detected language recorded
        conn.close()


def test_mixed_language_default_transcribe_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path, translate=False)
    conn = connect(cfg.paths.database)
    _video(cfg, SHA, "hinglish.mp4", conn, tmp_path)
    fake = _SilentWhisper(language="hi")
    monkeypatch.setattr("reel2notes.stages.transcribe.extract_audio", lambda *a, **k: Path(a[2]).write_bytes(b"w"))
    monkeypatch.setattr("reel2notes.stages.transcribe.load_whisper", lambda cfg: fake)
    run_stage(Stage.TRANSCRIBE, cfg, conn, _logger(), sleep=lambda s: None)
    assert fake.last_task == "transcribe"  # default


def test_very_short_reel_safe_timestamps() -> None:
    assert candidate_times(0.1, []) == [0.0, pytest.approx(0.05)]
    assert candidate_times(0.0, []) == [0.0] or candidate_times(0.0, []) == [0.0, 0.0] or len(candidate_times(0.0, [])) >= 1
    assert candidate_times(0.2, [0.1])[0] == 0.0


def test_whisper_translate_config_default() -> None:
    cfg = _cfg(tmp_path=Path("."))
    assert cfg.whisper.translate_to_english is False
    assert cfg.whisper.language is None
