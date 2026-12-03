from __future__ import annotations

import json
from typing import Any

import pytest

from reel2notes.llm.ollama_client import OllamaClient, OllamaError, _messages_with_feedback
from reel2notes.llm.validate import SchemaValidationError
from reel2notes.models.understanding import ReelUnderstanding

VALID = {
    "topic": "T", "one_line_summary": "S", "core_claim": "C", "content_type": "tip",
    "difficulty_guess": "beginner", "confidence": 0.5, "transcript_quality": "good",
}


def test_messages_with_feedback_pure() -> None:
    base = [{"role": "user", "content": "hi"}]
    assert _messages_with_feedback(base, "") == base
    out = _messages_with_feedback(base, "fix it")
    assert len(out) == 2 and out[1]["role"] == "user" and out[1]["content"] == "fix it"
    assert base == [{"role": "user", "content": "hi"}]  # not mutated


def test_chat_posts_message_and_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_post(self: OllamaClient, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        captured["path"] = path
        captured["payload"] = payload
        return {"message": {"role": "assistant", "content": json.dumps(VALID)}}

    monkeypatch.setattr(OllamaClient, "_post", fake_post)
    client = OllamaClient("http://x", timeout_seconds=12.0)
    out = client.chat(
        "qwen2.5vl:3b",
        [{"role": "user", "content": "hi", "images": ["QkFTRTY0"]}],
        format_schema={"type": "object"},
        keep_alive="5m",
        temperature=0.0,
    )
    assert json.loads(out)["topic"] == "T"
    assert captured["path"] == "/api/chat"
    p = captured["payload"]
    assert p["stream"] is False and p["keep_alive"] == "5m"
    assert p["format"] == {"type": "object"} and p["options"]["temperature"] == 0.0
    assert p["messages"][0]["images"] == ["QkFTRTY0"]  # optional images passed through
    assert p["model"] == "qwen2.5vl:3b"


def test_chat_missing_content_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(OllamaClient, "_post", lambda self, p, pl: {"message": {}})
    with pytest.raises(OllamaError):
        OllamaClient("http://x").chat("m", [{"role": "user", "content": "x"}])


def test_chat_transport_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: OllamaClient, p: str, pl: dict[str, Any]) -> dict[str, Any]:
        raise OllamaError("unreachable")

    monkeypatch.setattr(OllamaClient, "_post", boom)
    with pytest.raises(OllamaError):
        OllamaClient("http://x").chat("m", [{"role": "user", "content": "x"}])


def test_chat_validated_retries_on_invalid_output(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0, "last_messages": None}

    def fake_post(self: OllamaClient, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls["n"] += 1
        calls["last_messages"] = payload["messages"]
        if calls["n"] == 1:
            return {"message": {"content": "not json"}}
        return {"message": {"content": json.dumps(VALID)}}

    monkeypatch.setattr(OllamaClient, "_post", fake_post)
    client = OllamaClient("http://x")
    u = client.chat_validated(
        "m", [{"role": "user", "content": "go"}], ReelUnderstanding, max_retries=2
    )
    assert u.topic == "T"
    assert calls["n"] == 2
    # retry appended schema feedback as a user message
    assert calls["last_messages"][-1]["role"] == "user"  # type: ignore[index]
    assert "previous output was invalid" in calls["last_messages"][-1]["content"]  # type: ignore[index]


def test_chat_validated_exhausts_then_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        OllamaClient, "_post", lambda self, p, pl: {"message": {"content": "garbage"}}
    )
    client = OllamaClient("http://x")
    with pytest.raises(SchemaValidationError):
        client.chat_validated("m", [{"role": "user", "content": "x"}], ReelUnderstanding, max_retries=2)


def test_timeout_passed_to_urlopen(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResp:
        def __enter__(self) -> "FakeResp":
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"message": {"content": "{}"}}).encode()

    def fake_urlopen(req: object, timeout: float | None = None) -> FakeResp:
        captured["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    OllamaClient("http://x", timeout_seconds=7.5).chat("m", [{"role": "user", "content": "x"}])
    assert captured["timeout"] == 7.5
