from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from pydantic import BaseModel


class StageResult(BaseModel):
    stage: str
    processed: int = 0
    skipped: int = 0
    failed: int = 0

    @property
    def ok(self) -> bool:
        return self.failed == 0


def write_text_atomic(path: Path, text: str) -> None:
    """Write text to `path` atomically (tmp file + os.replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_json_atomic(path: Path, payload: str) -> None:
    write_text_atomic(path, payload)


def load_json(path: Path) -> object:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def free_gpu_memory(logger: object) -> None:
    """Best-effort GPU memory release. Safe when no CUDA/torch is present."""
    gc.collect()
    try:
        import torch  # type: ignore[import-not-found]  # optional; not a project dependency

        if torch.cuda.is_available():  # type: ignore[attr-defined]
            torch.cuda.empty_cache()  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 - cleanup must never crash the pipeline
        log_warning = getattr(logger, "warning", None)
        if callable(log_warning):
            log_warning("gpu_cleanup_skipped", error=str(exc))


def parse_vram_mib(text: str) -> int | None:
    """Parse `nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits` output.

    Returns total MiB used across listed GPUs, or None if nothing parseable.
    """
    total = 0
    found = False
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            total += int(float(line))
            found = True
        except ValueError:
            continue
    return total if found else None


def query_vram_mib() -> int | None:
    """Current GPU memory used in MiB via nvidia-smi, or None if unavailable."""
    binary = shutil.which("nvidia-smi")
    if binary is None:
        return None
    try:
        proc = subprocess.run(
            [binary, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_vram_mib(proc.stdout)


@dataclass
class _SamplerState:
    peak: int | None = None


class VramSampler:
    """Background thread sampling GPU memory to track peak VRAM per stage."""

    def __init__(self, interval_seconds: float = 0.1) -> None:
        self._interval = interval_seconds
        self._state = _SamplerState()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def peak_mib(self) -> int | None:
        return self._state.peak

    def _sample_once(self) -> None:
        current = query_vram_mib()
        if current is None:
            return
        if self._state.peak is None or current > self._state.peak:
            self._state.peak = current

    def _run(self) -> None:
        while not self._stop.is_set():
            self._sample_once()
            self._stop.wait(self._interval)

    def start(self) -> None:
        self._sample_once()
        self._thread = threading.Thread(target=self._run, name="vram-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._sample_once()


@contextmanager
def stage_span(logger: object, name: str) -> Iterator[None]:
    """Log stage_started/stage_finished with duration_seconds and peak_vram_mib."""
    sampler = VramSampler()
    sampler.start()
    started = time.monotonic()
    info = getattr(logger, "info", None)
    if callable(info):
        info("stage_started", stage=name)
    try:
        yield
    finally:
        sampler.stop()
        duration = time.monotonic() - started
        if callable(info):
            info(
                "stage_finished",
                stage=name,
                duration_seconds=round(duration, 3),
                peak_vram_mib=sampler.peak_mib,
            )
