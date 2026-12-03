from __future__ import annotations

from pathlib import Path

import pytest

from reel2notes.config import AppConfig, load_config

ROOT = Path(__file__).resolve().parents[1]


def test_load_repo_config() -> None:
    cfg = load_config(ROOT / "config.yaml")
    assert isinstance(cfg, AppConfig)
    # model names / thresholds come from config, not code
    assert cfg.whisper.model_size
    assert cfg.whisper.compute_type
    assert cfg.ollama.base_url.startswith("http")
    assert cfg.ollama.writer_model
    assert cfg.llm.max_retries == 2
    assert cfg.ffmpeg.audio_sample_rate == 16000
    assert cfg.ffmpeg.audio_channels == 1
    assert ".mp4" in cfg.video_extensions


def test_extension_normalization() -> None:
    cfg = AppConfig.model_validate(
        {
            "paths": {"inbox": "i", "cache": "c", "vault": "v", "database": "d.db"},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "m"},
            "video_extensions": ["MP4", ".Mov", "mkv"],
        }
    )
    assert cfg.video_extensions == [".mkv", ".mov", ".mp4"]


def test_missing_model_name_rejected() -> None:
    with pytest.raises(ValueError):
        AppConfig.model_validate(
            {
                "paths": {"inbox": "i", "cache": "c", "vault": "v", "database": "d.db"},
                "whisper": {"model_size": "", "compute_type": "float16"},
                "ollama": {"base_url": "http://x", "writer_model": "m"},
            }
        )


def test_negative_retry_threshold_rejected(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
paths: {inbox: i, cache: c, vault: v, database: d.db}
whisper: {model_size: small, compute_type: float16}
ollama: {base_url: "http://x", writer_model: m}
llm: {max_retries: -1}
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_config(cfg_file)
