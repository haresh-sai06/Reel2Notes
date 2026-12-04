from __future__ import annotations

import asyncio
import json
import threading
from collections import deque
from typing import Any, Deque


class ProgressEventBus:
    """Thread-safe in-memory event bus for pipeline progress.

    Synchronous pipeline code (possibly running in worker threads) emits events
    via `emit()`. The async FastAPI SSE endpoint consumes them via `subscribe()`.
    A short history buffer lets late joiners catch up on recent events.
    """

    def __init__(self, maxlen: int = 500) -> None:
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._history: Deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def _ensure_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)

    def emit(self, event: dict[str, Any]) -> None:
        """Emit a progress event from any thread. Never blocks, never raises."""
        self._ensure_loop()
        with self._lock:
            self._history.append(dict(event))
            if self._loop is not None and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self._queue.put(json.dumps(event, default=str)), self._loop)  # type: ignore[arg-type]

    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history)

    def clear(self) -> None:
        """Drop history. Used by tests to isolate the module-level bus."""
        with self._lock:
            self._history.clear()

    async def subscribe(self):
        """Async generator yielding JSON event strings for SSE."""
        # Replay recent history first so a fresh UI snapshot is consistent.
        for event in self.history():
            yield json.dumps(event, default=str)
        while True:
            payload = await self._queue.get()
            yield payload


bus = ProgressEventBus()
