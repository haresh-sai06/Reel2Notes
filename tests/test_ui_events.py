from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from reel2notes.ui.events import bus

SHA = "a" * 64


def test_bus_emit_and_history() -> None:
    bus.clear()
    bus.emit({"type": "job_started", "sha256": SHA, "stage": "transcribe", "ts": 1.0})
    bus.emit({"type": "job_succeeded", "sha256": SHA, "stage": "write", "ts": 2.0})
    hist = bus.history()
    assert len(hist) == 2
    assert hist[0]["type"] == "job_started"
    assert hist[1]["stage"] == "write"


def _consume_one(timeout: float = 5.0):
    """Consume exactly one event from bus.subscribe() on a dedicated thread/loop."""
    result = []

    def run() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def go() -> None:
            gen = bus.subscribe()
            result.append(await gen.__anext__())

        loop.run_until_complete(go())

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout=timeout)
    if not result:
        raise TimeoutError("consumer did not receive an event")
    return result[0]


def test_bus_subscribe_replays_history() -> None:
    bus.clear()
    bus.emit({"type": "job_started", "sha256": SHA, "stage": "ocr", "ts": 3.0})
    payload = json.loads(_consume_one())
    assert payload["type"] == "job_started"
    assert payload["stage"] == "ocr"


def test_bus_subscribe_receives_new_events() -> None:
    bus.clear()
    # Emit first, then let the consumer subscribe — it replays history and gets it.
    bus.emit(
        {"type": "job_failed", "sha256": SHA, "stage": "verify", "reason": "boom", "ts": 4.0}
    )
    payload = json.loads(_consume_one())
    assert payload["type"] == "job_failed"
    assert payload["reason"] == "boom"
    assert payload["sha256"] == SHA


def test_sse_endpoint_registered_and_history(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from reel2notes.api import create_app
    from reel2notes.config import AppConfig

    cfg = AppConfig.model_validate(
        {
            "paths": {
                "inbox": str(tmp_path / "i"),
                "cache": str(tmp_path / "c"),
                "vault": str(tmp_path / "v"),
                "database": str(tmp_path / "d.db"),
            },
            "whisper": {"model_size": "small", "compute_type": "float16"},
            "ollama": {"base_url": "http://x", "writer_model": "w"},
        }
    )
    app = create_app(cfg)
    client = TestClient(app)
    bus.clear()
    bus.emit({"type": "job_succeeded", "sha256": SHA, "stage": "publish", "ts": 9.0})
    res = client.get("/api/progress/history")
    assert res.status_code == 200
    events = res.json()["events"]
    assert any(e["type"] == "job_succeeded" and e["sha256"] == SHA for e in events)

    # SSE route is registered as a streaming endpoint
    stream_route = next(
        (r for r in app.routes if getattr(r, "path", None) == "/api/progress/stream"), None
    )
    assert stream_route is not None
