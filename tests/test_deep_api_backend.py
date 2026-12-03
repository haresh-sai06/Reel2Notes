from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, mark_running, mark_succeeded
from reel2notes.models.job import Stage
from reel2notes.models.writing import BeginnerNote, DeepNote, IntermediateNote
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.write import WriteProcessor  # noqa: F401

SHA = "a" * 64
P = lambda text, source="reel": {"text": text, "source": source}  # noqa: E731

BEGINNER = {"definition": [P("d")], "intuition": [P("i")], "analogy": P("a", "background"),
            "tiny_example": P("e"), "why_it_matters": [P("w")], "self_check_questions": ["1", "2", "3"], "conflicts": []}
INTERMEDIATE = {"how_it_works": [P("s")], "trade_offs": [P("t", "background")], "working_code": [],
                "common_mistakes": [P("m", "background")], "when_not_to_use": [P("n", "background")], "conflicts": []}
DEEP = {"internals": [P("i")], "formal_definition": [P("f", "background")], "edge_cases": [P("e", "background")],
        "performance": [P("p", "background")], "further_reading": ["search for: x"],
        "interview_questions": [{"question": "q", "answer_outline": "a"}] * 5, "conflicts": []}


def _cfg(tmp_path: Path, backend: str = "local") -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "i"), "cache": str(tmp_path / "c"),
                      "vault": str(tmp_path / "v"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
            "write": {"deep_level_backend": backend, "api_model": "api-x", "api_base_url": "http://api", "api_key_env": "K"},
        }
    )


class _FakeLocal:
    def __init__(self, **kw: object) -> None:
        self.unloaded = 0
        self.levels: list[str] = []

    def chat_validated(self, model: str, messages: list[dict], schema: type, **kw: object):
        content = messages[0]["content"]
        if "BEGINNER-level" in content:
            self.levels.append("beginner")
            return BeginnerNote.model_validate(BEGINNER)
        if "INTERMEDIATE-level" in content:
            self.levels.append("intermediate")
            return IntermediateNote.model_validate(INTERMEDIATE)
        self.levels.append("deep")
        return DeepNote.model_validate(DEEP)

    def unload(self, model: str, keep_alive: int = 0) -> None:
        self.unloaded += 1


class _FakeApi:
    instances: list["_FakeApi"] = []

    def __init__(self, base_url: str, model: str, api_key_env: str = "", timeout_seconds: float = 0) -> None:
        self.model = model
        self.base_url = base_url
        self.seen_prompts: list[str] = []
        _FakeApi.instances.append(self)

    def chat_validated(self, messages: list[dict], schema: type, **kw: object):
        self.seen_prompts.append(messages[0]["content"])
        return DeepNote.model_validate(DEEP)


@pytest.fixture(autouse=True)
def _reset() -> None:
    _FakeApi.instances = []


def _seed(tmp_path: Path, cfg: AppConfig) -> sqlite3.Connection:
    d = cfg.paths.cache / SHA
    d.mkdir(parents=True)
    (d / "transcript.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "R.mp4", "language": "en", "duration_seconds": 1.0,
        "model_size": "small", "compute_type": "float16", "created": "t",
        "segments": [{"index": 0, "start": 0.0, "end": 1.0, "text": "x"}],
    }), encoding="utf-8")
    cfg.paths.vault.mkdir(parents=True)
    conn = connect(cfg.paths.database)
    add_video(conn, SHA, str(tmp_path / "R.mp4"))
    mark_running(conn, SHA, Stage.TRANSCRIBE)
    mark_succeeded(conn, SHA, Stage.TRANSCRIBE)
    return conn


def test_deep_level_backend_local_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path, "local")
    conn = _seed(tmp_path, cfg)
    import reel2notes.stages.writing as w

    holder: dict[str, _FakeLocal] = {}
    monkeypatch.setattr(w, "OllamaClient", lambda **kw: holder.setdefault("c", _FakeLocal(**kw)))
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    result = run_stage(Stage.WRITE, cfg, conn, logger, sleep=lambda s: None)
    assert result.processed == 1
    assert sorted(holder["c"].levels) == ["beginner", "deep", "intermediate"]  # all 3 local
    assert holder["c"].unloaded >= 1  # local writer unloaded
    assert _FakeApi.instances == []  # no API used


def test_deep_level_backend_api_sends_only_deep_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg(tmp_path, "api")
    conn = _seed(tmp_path, cfg)
    import reel2notes.stages.writing as w

    local_holder: dict[str, _FakeLocal] = {}
    monkeypatch.setattr(w, "OllamaClient", lambda **kw: local_holder.setdefault("c", _FakeLocal(**kw)))
    monkeypatch.setattr(w, "ApiChatClient", _FakeApi)
    logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    result = run_stage(Stage.WRITE, cfg, conn, logger, sleep=lambda s: None)
    assert result.processed == 1

    # local writer used ONLY for beginner + intermediate, unloaded before API
    assert sorted(local_holder["c"].levels) == ["beginner", "intermediate"]
    assert local_holder["c"].unloaded >= 1

    # API model used ONLY for deep; only deep-level prompt sent
    assert len(_FakeApi.instances) == 1
    api = _FakeApi.instances[0]
    assert api.model == "api-x" and api.base_url == "http://api"
    assert len(api.seen_prompts) == 1
    assert "DEEP-level" in api.seen_prompts[0]
    assert "BEGINNER-level" not in api.seen_prompts[0] and "INTERMEDIATE-level" not in api.seen_prompts[0]


def test_deep_level_backend_config_values(tmp_path: Path) -> None:
    assert _cfg(tmp_path, "api").write.deep_level_backend == "api"
    assert _cfg(tmp_path, "local").write.deep_level_backend == "local"
    import pytest

    with pytest.raises(ValueError):
        _cfg(tmp_path, "bogus")
