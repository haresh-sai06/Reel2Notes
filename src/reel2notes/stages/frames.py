from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from reel2notes.models.artifacts import FrameInfo, FramesDocument
from reel2notes.models.job import Stage, Video
from reel2notes.stages.common import write_json_atomic
from reel2notes.stages.pipeline import ProcessOutcome, StageContext, register_processor

_SCENE_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


# ---------- pure logic ----------

def parse_scene_timestamps(stderr: str) -> list[float]:
    """Extract scene-change timestamps (seconds) from ffmpeg `showinfo` output."""
    times = [float(m.group(1)) for m in _SCENE_PTS_RE.finditer(stderr)]
    return sorted(set(times))


def parse_duration_seconds(text: str) -> float | None:
    """Parse ffprobe duration output. Returns None if not a positive number."""
    try:
        value = float(text.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def candidate_times(duration: float | None, scene_times: list[float], epsilon: float = 0.05) -> list[float]:
    """Candidate timestamps: always first frame (0.0), scene changes, always last.

    Clamped to [0, duration], sorted, de-duplicated within `epsilon`. Pure.
    """
    times = [0.0, *scene_times]
    if duration is not None and duration > 0:
        times.append(max(0.0, duration - epsilon))
    clamped = sorted(t for t in times if t >= 0.0)
    if duration is not None and duration > 0:
        clamped = [t for t in clamped if t <= duration]
    result: list[float] = []
    for t in clamped:
        if not result or t - result[-1] >= epsilon:
            result.append(t)
    return result or [0.0]


def ahash_gray16x16(pixels: list[int]) -> int:
    """Average hash of a 16x16 grayscale image -> 64-bit int. Pure.

    bit i = pixel_i >= mean. `pixels` must have exactly 256 entries 0-255.
    """
    if len(pixels) != 256:
        raise ValueError(f"need exactly 256 grayscale pixels, got {len(pixels)}")
    mean = sum(pixels) / 256.0
    value = 0
    for i, px in enumerate(pixels):
        if px >= mean:
            value |= 1 << i
    return value


def hamming_distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def scale_filter(max_long_edge: int) -> str:
    """ffmpeg scale filter: long edge <= max_long_edge, no upscale, keep aspect."""
    return (
        f"scale='if(gt(iw,ih),min({max_long_edge},iw),-2)'"
        f":'if(gt(iw,ih),-2,min({max_long_edge},ih))'"
    )


def _evenly_pick_indices(n: int, k: int) -> list[int]:
    if k >= n:
        return list(range(n))
    if k <= 0:
        return []
    step = (n - 1) / k
    return sorted({round(i * step) for i in range(k)})


def cap_indices(n: int, cap: int) -> list[int]:
    """Indices to keep: <=cap, always first+last, evenly sample middle. Pure."""
    if cap <= 0 or n <= 0:
        return []
    if n <= cap:
        return list(range(n))
    if cap == 1:
        return [0]
    middle = _evenly_pick_indices(n - 2, cap - 2)
    return [0, *[i + 1 for i in middle], n - 1]


def select_kept_indices(
    timestamps: list[float], phashes: list[int], phash_threshold: int, cap: int
) -> list[int]:
    """Sorted-by-time input -> kept original indices.

    drop near-duplicates (keep first occurrence) -> always re-add first/last
    -> cap (keep first/last). Pure logic.
    """
    n = len(timestamps)
    if n == 0:
        return []
    order = sorted(range(n), key=lambda i: timestamps[i])
    first, last = order[0], order[-1]

    kept: list[int] = []
    for i in order:
        if all(hamming_distance(phashes[i], phashes[k]) > phash_threshold for k in kept):
            kept.append(i)
    if first not in kept:
        kept.append(first)
    if last not in kept:
        kept.append(last)
    kept.sort(key=lambda i: timestamps[i])

    # cap on the filtered list, preserving first/last of `kept`
    m = len(kept)
    if m > cap and cap >= 1:
        picked_local = cap_indices(m, cap)
        kept = [kept[j] for j in picked_local]
    return kept


# ---------- ffmpeg side effects ----------

def _run(cmd: list[str], *, timeout: int = 120, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=text, check=False, timeout=timeout)


def probe_duration(ffprobe_binary: str, source: Path) -> float | None:
    proc = _run(
        [ffprobe_binary, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(source)]
    )
    if proc.returncode != 0:
        return None
    return parse_duration_seconds(proc.stdout)


def scene_timestamps(ffmpeg_binary: str, source: Path, threshold: float) -> list[float]:
    proc = _run(
        [ffmpeg_binary, "-i", str(source), "-filter:v", f"select='gt(scene,{threshold})',showinfo", "-f", "null", "-"]
    )
    return parse_scene_timestamps(proc.stderr)


def extract_frame(
    ffmpeg_binary: str, source: Path, timestamp: float, dest: Path, scale: str, quality: int
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = _run(
        [
            ffmpeg_binary, "-y",
            "-ss", f"{max(0.0, timestamp):.3f}",
            "-i", str(source),
            "-frames:v", "1",
            "-vf", scale,
            "-q:v", str(quality),
            str(dest),
        ]
    )
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError(f"ffmpeg frame extraction failed at t={timestamp}: {proc.stderr.strip()[-1000:]}")


def perceptual_hash(ffmpeg_binary: str, image: Path) -> int:
    """aHash via ffmpeg raw grayscale output (no image library dependency)."""
    proc = subprocess.run(
        [ffmpeg_binary, "-i", str(image), "-vf", "scale=16:16", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg phash failed for {image}")
    pixels = list(proc.stdout[:256])
    if len(pixels) != 256:
        raise RuntimeError(f"could not read 256 grayscale pixels from {image}")
    return ahash_gray16x16(pixels)


def _load_cached(path: Path) -> FramesDocument | None:
    if not path.exists():
        return None
    try:
        return FramesDocument.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - corrupt cache -> rebuild
        return None


@dataclass
class FramesProcessor:
    """Stage `frames`."""

    stage: Stage = Stage.FRAMES
    requires: tuple[Stage, ...] | None = (Stage.TRANSCRIBE,)

    def setup(self, ctx: StageContext) -> None:
        return None

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha256 = video.sha256
        cache_dir = cfg.paths.cache / sha256
        out_path = cache_dir / "frames" / "frames.json"
        if _load_cached(out_path) is not None:
            return ProcessOutcome(skipped=True)

        video_path = Path(video.path)
        if not video_path.exists():
            raise FileNotFoundError(f"video file not found: {video_path}")

        fcfg = cfg.frames
        ffmpeg = cfg.ffmpeg.binary
        from pathlib import Path
        ffmpeg_path = Path(ffmpeg)
        ffprobe = str(ffmpeg_path.parent / "ffprobe.exe")
        duration = probe_duration(ffprobe, video_path)
        scenes = scene_timestamps(ffmpeg, video_path, fcfg.scene_threshold)
        times = candidate_times(duration, scenes)
        scale = scale_filter(fcfg.max_long_edge)

        frames_dir = cache_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="reel2notes_frames_") as tmp:
            staging = Path(tmp)
            staged_pairs: list[tuple[float, int, Path]] = []  # (timestamp, phash, src)
            for i, t in enumerate(times):
                staged = staging / f"cand_{i:04d}.jpg"
                try:
                    extract_frame(ffmpeg, video_path, t, staged, scale, fcfg.jpeg_quality)
                except RuntimeError:
                    continue  # a timestamp that can't be extracted is skipped
                phash = perceptual_hash(ffmpeg, staged)
                staged_pairs.append((round(t, 3), phash, staged))

            staged_pairs.sort(key=lambda p: p[0])
            timestamps = [p[0] for p in staged_pairs]
            phashes = [p[1] for p in staged_pairs]
            kept_idx = select_kept_indices(
                timestamps, phashes, fcfg.phash_threshold, fcfg.max_frames
            )

            final_frames: list[FrameInfo] = []
            for new_index, orig in enumerate(kept_idx):
                _ts, _ph, src = staged_pairs[orig]
                dest = frames_dir / f"frame_{new_index:04d}.jpg"
                shutil.copy2(src, dest)
                final_frames.append(
                    FrameInfo(
                        index=new_index,
                        timestamp_seconds=timestamps[orig],
                        file=dest.name,
                        phash=phashes[orig],
                    )
                )

        doc = FramesDocument(
            sha256=sha256,
            video=video_path.name,
            duration_seconds=duration,
            scene_threshold=fcfg.scene_threshold,
            max_frames=fcfg.max_frames,
            phash_threshold=fcfg.phash_threshold,
            max_long_edge=fcfg.max_long_edge,
            created=datetime.now(timezone.utc).isoformat(),
            frames=final_frames,
        )
        write_json_atomic(out_path, doc.model_dump_json(indent=2))
        FramesDocument.model_validate_json(out_path.read_text(encoding="utf-8"))
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        return None


register_processor(FramesProcessor())
