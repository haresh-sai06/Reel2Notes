from __future__ import annotations

from pathlib import Path

from reel2notes.config import _apply_env_overrides, load_config

BASE = """
paths: {inbox: data/inbox, cache: data/cache, vault: data/vault, database: data/reel2notes.db}
whisper: {model_size: small, compute_type: float16}
ollama: {base_url: "http://127.0.0.1:11434", writer_model: qwen2.5:7b-instruct}
llm: {max_retries: 2}
video_extensions: [.mp4]
"""


def test_nested_section_key_override() -> None:
    raw = {"ollama": {"base_url": "http://x", "writer_model": "w"}, "llm": {"max_retries": 2}}
    out = _apply_env_overrides(raw, {"REEL2NOTES_OLLAMA_BASE_URL": "http://ollama:11434", "REEL2NOTES_LLM_MAX_RETRIES": "0"})
    assert out["ollama"]["base_url"] == "http://ollama:11434"  # scalar string
    assert out["llm"]["max_retries"] == 0  # yaml-parsed int


def test_top_level_key_override() -> None:
    raw = {"video_extensions": [".mp4"]}
    out = _apply_env_overrides(raw, {"REEL2NOTES_VIDEO_EXTENSIONS": "[.mov, .mkv]"})
    assert out["video_extensions"] == [".mov", ".mkv"]


def test_unrelated_env_ignored() -> None:
    raw = {"ollama": {"base_url": "x"}}
    out = _apply_env_overrides(raw, {"PATH": "x", "REEL2NOTES_": "x", "HOME": "y"})
    assert out == {"ollama": {"base_url": "x"}}


def test_load_config_with_env(tmp_path: Path, monkeypatch) -> None:
    f = tmp_path / "config.yaml"
    f.write_text(BASE, encoding="utf-8")
    monkeypatch.setenv("REEL2NOTES_OLLAMA_BASE_URL", "http://host.docker.internal:11434")
    monkeypatch.setenv("REEL2NOTES_PATHS_DATABASE", "/data/reel2notes.db")
    monkeypatch.setenv("REEL2NOTES_WHISPER_MODEL_SIZE", "medium")
    cfg = load_config(f)
    assert cfg.ollama.base_url == "http://host.docker.internal:11434"
    assert cfg.paths.database.name == "reel2notes.db"
    assert cfg.whisper.model_size == "medium"
