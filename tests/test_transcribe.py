from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from reel2notes.stages.transcribe import (
    build_ffmpeg_command,
    discover_videos,
    extract_audio,
    sha256_file,
)

EXTS = [".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"]


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    data = b"reel-bytes" * 100_000
    f = tmp_path / "reel.mp4"
    f.write_bytes(data)
    assert sha256_file(f) == hashlib.sha256(data).hexdigest()


def test_sha256_file_empty(tmp_path: Path) -> None:
    f = tmp_path / "empty.mp4"
    f.write_bytes(b"")
    assert sha256_file(f) == hashlib.sha256(b"").hexdigest()


def test_sha256_file_streaming_chunks(tmp_path: Path) -> None:
    data = bytes(range(256)) * 10
    f = tmp_path / "x.bin"
    f.write_bytes(data)
    assert sha256_file(f, chunk_size=7) == hashlib.sha256(data).hexdigest()


def test_discover_videos_filters_and_sorts(tmp_path: Path) -> None:
    (tmp_path / "b.mp4").write_bytes(b"1")
    (tmp_path / "a.MOV").write_bytes(b"1")
    (tmp_path / "c.txt").write_text("no", encoding="utf-8")
    (tmp_path / "d.mkv").write_bytes(b"1")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "nested.mp4").write_bytes(b"1")  # not recursive
    names = [p.name for p in discover_videos(tmp_path, EXTS)]
    assert names == ["a.MOV", "b.mp4", "d.mkv"]


def test_discover_videos_missing_inbox(tmp_path: Path) -> None:
    assert discover_videos(tmp_path / "nope", EXTS) == []


def test_build_ffmpeg_command_16k_mono() -> None:
    cmd = build_ffmpeg_command("ffmpeg", Path("in.mp4"), Path("out.wav"), 16000, 1)
    assert cmd[0] == "ffmpeg"
    assert "-ar" in cmd and cmd[cmd.index("-ar") + 1] == "16000"
    assert "-ac" in cmd and cmd[cmd.index("-ac") + 1] == "1"
    assert cmd[cmd.index("-acodec") + 1] == "pcm_s16le"
    assert "-vn" in cmd
    assert cmd[-1] == "out.wav"
    assert "-y" in cmd


def test_extract_audio_failure_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class Proc:
        returncode = 1
        stderr = "boom"

    monkeypatch.setattr(
        "reel2notes.stages.transcribe.subprocess.run", lambda *a, **k: Proc()
    )
    with pytest.raises(RuntimeError):
        extract_audio("ffmpeg", tmp_path / "in.mp4", tmp_path / "out.wav", 16000, 1)


def test_extract_audio_missing_binary_raises(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        extract_audio(
            "definitely-not-a-real-ffmpeg-binary", tmp_path / "in.mp4", tmp_path / "out.wav", 16000, 1
        )
