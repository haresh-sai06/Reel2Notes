from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from reel2notes.config import AppConfig
from reel2notes.db import add_video, connect, get_stage_run, mark_running, mark_succeeded
from reel2notes.models.job import JobStatus, Stage
from reel2notes.models.writing import BeginnerNote, DeepNote, IntermediateNote
from reel2notes.stages.pipeline import run_stage
from reel2notes.stages.write import WriteProcessor  # noqa: F401 - registers

SHA = "c" * 64

P = lambda text, source="reel": {"text": text, "source": source}  # noqa: E731

VALID_BEGINNER = {
    "definition": [P("a cache stores results")], "intuition": [P("reuse past work", "background")],
    "analogy": P("like a notepad", "background"), "tiny_example": P("memoize fib"),
    "why_it_matters": [P("faster")], "self_check_questions": ["q1", "q2", "q3"], "conflicts": [],
}
VALID_INTERMEDIATE = {
    "how_it_works": [P("look up key"), P("store value")], "trade_offs": [P("memory vs speed", "background")],
    "working_code": [{"language": "python", "code": "x = cache.get(k)", "what_it_does": "read", "source": "reel"}],
    "common_mistakes": [P("stale data", "background")], "when_not_to_use": [P("small inputs", "background")], "conflicts": [],
}
VALID_DEEP = {
    "internals": [P("hash table")], "formal_definition": [P("C = hit/(hit+miss)", "background")],
    "edge_cases": [P("cache stampede", "background")], "performance": [P("O(1)", "background")],
    "further_reading": ["search for: cache replacement policies"],
    "interview_questions": [{"question": f"q{i}", "answer_outline": "a"} for i in range(5)], "conflicts": [],
}


def _cfg(tmp_path: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "paths": {"inbox": str(tmp_path / "inbox"), "cache": str(tmp_path / "cache"),
                      "vault": str(tmp_path / "vault"), "database": str(tmp_path / "d.db")},
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
        }
    )


def _setup(tmp_path: Path) -> AppConfig:
    cfg = _cfg(tmp_path)
    d = cfg.paths.cache / SHA
    d.mkdir(parents=True)
    (d / "transcript.json").write_text(json.dumps({
        "sha256": SHA, "source_file": "My Reel.mp4", "language": "en", "duration_seconds": 3.0,
        "model_size": "small", "compute_type": "float16", "created": "t",
        "segments": [{"index": 0, "start": 0.0, "end": 1.0, "text": "caching"}],
    }), encoding="utf-8")
    cfg.paths.vault.mkdir(parents=True)
    conn = connect(cfg.paths.database)
    add_video(conn, SHA, str(tmp_path / "My Reel.mp4"))
    mark_running(conn, SHA, Stage.TRANSCRIBE)
    mark_succeeded(conn, SHA, Stage.TRANSCRIBE)
    return cfg


class _FakeOllama:
    instances: list["_FakeOllama"] = []
    mode = "valid"

    def __init__(self, **kw: object) -> None:
        self.chat_calls = 0
        self.unloaded_with: int | None = None
        _FakeOllama.instances.append(self)

    def chat_validated(self, model: str, messages: list[dict], schema: type, **kw: object):
        self.chat_calls += 1
        if _FakeOllama.mode == "garbage":
            from reel2notes.llm.validate import SchemaValidationError

            raise SchemaValidationError("invalid", attempts=3, last_error="x", raw_output="x")
        if schema is BeginnerNote:
            return BeginnerNote.model_validate(VALID_BEGINNER)
        if schema is IntermediateNote:
            return IntermediateNote.model_validate(VALID_INTERMEDIATE)
        return DeepNote.model_validate(VALID_DEEP)

    def unload(self, model: str, keep_alive: int = 0) -> None:
        self.unloaded_with = keep_alive


@pytest.fixture(autouse=True)
def _reset() -> None:
    _FakeOllama.instances = []
    _FakeOllama.mode = "valid"


def _logger() -> SimpleNamespace:
    return SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)


def test_write_three_levels_one_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _setup(tmp_path)
    import reel2notes.stages.writing as w

    monkeypatch.setattr(w, "OllamaClient", _FakeOllama)
    conn: sqlite3.Connection = connect(cfg.paths.database)

    result = run_stage(Stage.WRITE, cfg, conn, _logger(), sleep=lambda s: None)
    assert result.processed == 1 and result.failed == 0

    notes = list(cfg.paths.vault.glob("*.md"))
    assert len(notes) == 1
    md = notes[0].read_text(encoding="utf-8")
    # three separate passes -> three levels
    assert "# Beginner" in md and "# Intermediate" in md and "# Deep" in md
    # source tagging
    assert "[reel]" in md and "[background]" in md
    # required fields rendered
    assert "## Definition" in md and "## Analogy" in md and "## Tiny example" in md and "## Why it matters" in md
    assert "Self-check questions" in md
    assert "## How it works" in md and "## Trade-offs" in md and "## Working code" in md
    assert "## Common mistakes" in md and "When NOT to use it" in md
    assert "## Internals" in md and "## Formal definition" in md and "Edge cases" in md
    assert "Performance" in md and "## Further reading" in md and "Interview-style questions" in md
    assert "search for:" in md
    # frontmatter
    fm = yaml.safe_load(md.split("---")[1])
    assert fm["title"] and fm["source_file"] == "My Reel.mp4" and fm["sha256"] == SHA and fm["status"] == "draft"
    assert "created" in fm

    fake = _FakeOllama.instances[-1]
    assert fake.chat_calls == 3  # three separate passes
    assert fake.unloaded_with == 0  # writer unloaded after batch
    assert get_stage_run(conn, SHA, Stage.WRITE).status == JobStatus.SUCCEEDED  # type: ignore[union-attr]
    # validated outputs cached
    for level in ("beginner", "intermediate", "deep"):
        assert (cfg.paths.cache / SHA / "write" / f"{level}.json").exists()


def test_write_writer_loaded_once_for_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # two videos -> one writer instance (loaded once for whole batch)
    cfg = _setup(tmp_path)
    d2 = cfg.paths.cache / ("d" * 64)
    d2.mkdir(parents=True)
    (d2 / "transcript.json").write_text(json.dumps({
        "sha256": "d" * 64, "source_file": "B.mp4", "language": "en", "duration_seconds": 1.0,
        "model_size": "small", "compute_type": "float16", "created": "t",
        "segments": [{"index": 0, "start": 0.0, "end": 1.0, "text": "x"}],
    }), encoding="utf-8")
    conn = connect(cfg.paths.database)
    add_video(conn, "d" * 64, str(tmp_path / "B.mp4"))
    mark_running(conn, "d" * 64, Stage.TRANSCRIBE)
    mark_succeeded(conn, "d" * 64, Stage.TRANSCRIBE)

    import reel2notes.stages.writing as w

    monkeypatch.setattr(w, "OllamaClient", _FakeOllama)
    result = run_stage(Stage.WRITE, cfg, conn, _logger(), sleep=lambda s: None)
    assert result.processed == 2
    assert len(_FakeOllama.instances) == 1  # writer model loaded once for whole batch
    assert _FakeOllama.instances[0].chat_calls == 6


def test_write_schema_invalid_then_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _setup(tmp_path)
    import reel2notes.stages.writing as w

    _FakeOllama.mode = "garbage"
    monkeypatch.setattr(w, "OllamaClient", _FakeOllama)
    conn = connect(cfg.paths.database)
    result = run_stage(Stage.WRITE, cfg, conn, _logger(), sleep=lambda s: None)
    assert result.failed >= 1
    run = get_stage_run(conn, SHA, Stage.WRITE)
    assert run is not None and run.status == JobStatus.FAILED
    assert not list(cfg.paths.vault.glob("*.md"))
