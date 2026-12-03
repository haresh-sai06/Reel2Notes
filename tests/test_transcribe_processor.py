from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, get_stage_run
from reel2notes.models.job import JobStatus, Stage
from reel2notes.models.transcript import Transcript
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.transcribe import TranscribeProcessor  # noqa: F401 - registers

SHA = "f" * 64


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {
                "inbox": str(tmp_path / "inbox"),
                "cache": str(tmp_path / "cache"),
                "vault": str(tmp_path / "vault"),
                "database": str(tmp_path / "db.sqlite"),
            },
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://127.0.0.1:11434", "writer_model": "m"},
        }
    )


class _FakeWhisper:
    def __init__(self) -> None:
        self.calls = 0
        self.unloaded = False
        self.model = SimpleNamespace(unload_model=self._unload)

    def _unload(self) -> None:
        self.unloaded = True

    def transcribe(self, audio: str, beam_size: int, language: str | None, task: str = "transcribe"):
        self.calls += 1
        segs = [
            SimpleNamespace(start=0.0, end=1.0, text=" hello "),
            SimpleNamespace(start=1.0, end=2.5, text="world"),
        ]
        return iter(segs), SimpleNamespace(language="en", duration=2.5)


def test_transcribe_processor_end_to_end_idempotent_and_unloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _cfg(tmp_path)
    video = tmp_path / "inbox" / "reel.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"fake-video-bytes")

    def fake_extract(binary: str, source: Path, dest: Path, rate: int, channels: int) -> None:
        assert rate == 16000 and channels == 1
        dest.write_bytes(b"RIFFwav")

    fake = _FakeWhisper()
    monkeypatch.setattr("reel2notes.stages.transcribe.extract_audio", fake_extract)
    monkeypatch.setattr("reel2notes.stages.transcribe.load_whisper", lambda cfg: fake)

    conn: sqlite3.Connection = connect(cfg.paths.database)
    add_video(conn, SHA, str(video))
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    first = run_stage(Stage.TRANSCRIBE, cfg, conn, logger, sleep=lambda s: None)
    assert first.processed == 1 and first.failed == 0 and first.skipped == 0
    assert fake.calls == 1 and fake.unloaded is True  # one GPU model; unloaded after stage

    cache_dir = cfg.paths.cache / SHA
    transcript = Transcript.model_validate_json((cache_dir / "transcript.json").read_text(encoding="utf-8"))
    assert transcript.sha256 == SHA
    assert transcript.source_file == "reel.mp4"
    assert transcript.full_text == "hello world"
    assert len(transcript.segments) == 2
    assert (cache_dir / "audio.wav").exists()
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]

    # idempotent re-run: stage already succeeded -> nothing runnable
    second = run_stage(Stage.TRANSCRIBE, cfg, conn, logger, sleep=lambda s: None)
    assert second.processed == 0 and second.skipped == 0 and second.failed == 0
    assert fake.calls == 1


def test_transcribe_processor_uses_cached_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _cfg(tmp_path)
    video = tmp_path / "inbox" / "reel.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"fake-video-bytes")

    # pre-seed valid cache keyed by sha256
    cache_dir = cfg.paths.cache / SHA
    cache_dir.mkdir(parents=True)
    cached = Transcript(
        sha256=SHA,
        source_file="reel.mp4",
        language="en",
        duration_seconds=1.0,
        model_size="small",
        compute_type="float16",
        created="2026-01-01T00:00:00+00:00",
        segments=[],
    )
    (cache_dir / "transcript.json").write_text(cached.model_dump_json(), encoding="utf-8")

    fake = _FakeWhisper()
    monkeypatch.setattr("reel2notes.stages.transcribe.load_whisper", lambda cfg: fake)
    called_extract = False

    def fake_extract(*a: object, **k: object) -> None:
        nonlocal called_extract
        called_extract = True

    monkeypatch.setattr("reel2notes.stages.transcribe.extract_audio", fake_extract)

    conn = connect(cfg.paths.database)
    add_video(conn, SHA, str(video))
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)

    result = run_stage(Stage.TRANSCRIBE, cfg, conn, logger, sleep=lambda s: None)
    assert result.skipped == 1 and result.processed == 0 and result.failed == 0
    assert fake.calls == 0 and called_extract is False  # cached output keyed by sha256
    assert get_stage_run(conn, SHA, Stage.TRANSCRIBE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
