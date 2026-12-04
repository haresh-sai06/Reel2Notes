from __future__ import annotations

import base64
import difflib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from reel2notes.config import AppConfig
from reel2notes.llm import make_llm_client
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.llm.validate import run_with_retries
from reel2notes.models.artifacts import FramesDocument, OcrDocument
from reel2notes.models.job import Stage, Video
from reel2notes.models.transcript import Transcript
from reel2notes.models.understanding import ReelUnderstanding, UnderstandingDocument
from reel2notes.stages.common import write_json_atomic
from reel2notes.stages.pipeline import ProcessOutcome, StageContext, register_processor

_SYSTEM_PROMPT = """\
You are a careful study-note assistant. You receive a tech reel's transcript,
on-screen text (OCR), and optional frames from the video. Rules:
- Use ONLY what is in the provided inputs. NEVER invent facts, sources, code,
  numbers, or claims. If something is not stated, say "unclear".
- Code snippets must be verbatim from the transcript/OCR; do not fabricate code.
- Flag anything oversimplified or likely wrong in claims_to_verify with why.
- Distinguish what the reel actually says (explanation_from_reel /
  what_it_does) from what you infer (implied_prerequisites / claims_to_verify).
- confidence in [0,1]; transcript_quality reflects input quality, not the reel.
- Output ONLY a single JSON object matching the required schema. No prose.
"""


# ---------- pure logic ----------

def select_frames(frames: list[Path], max_frames: int) -> list[Path]:
    """Evenly pick up to `max_frames`. Pure."""
    n = len(frames)
    if max_frames <= 0 or n == 0:
        return []
    if n <= max_frames:
        return list(frames)
    step = (n - 1) / (max_frames - 1) if max_frames > 1 else 0
    idxs = sorted({round(i * step) for i in range(max_frames)})
    return [frames[i] for i in idxs]


def build_understanding_prompt(
    transcript_text: str,
    ocr_text: str,
    transcript_quality_hint: str,
    *,
    has_images: bool,
) -> str:
    """User prompt. Pure logic."""
    return (
        "Analyze this tech reel and return ONLY the required JSON.\n"
        f"transcript_quality hint: {transcript_quality_hint}\n"
        f"images_attached: {has_images}\n\n"
        "=== TRANSCRIPT (speech-to-text; may be noisy) ===\n"
        f"{transcript_text or '(no transcript available)'}\n\n"
        "=== ON-SCREEN TEXT (OCR; may contain errors) ===\n"
        f"{ocr_text or '(no on-screen text detected)'}\n"
    )


def diff_understanding(a: ReelUnderstanding, b: ReelUnderstanding, *, label_a: str, label_b: str) -> str:
    """Unified diff of two ReelUnderstanding JSON dumps. Pure logic."""
    ja = json.dumps(a.model_dump(mode="json"), indent=2, sort_keys=True).splitlines(keepends=True)
    jb = json.dumps(b.model_dump(mode="json"), indent=2, sort_keys=True).splitlines(keepends=True)
    return "".join(difflib.unified_diff(ja, jb, fromfile=label_a, tofile=label_b))


def encode_image_b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


# ---------- processor ----------

@dataclass
class UnderstandProcessor:
    """Stage `understand`. Local VLM via Ollama; text-only fallback; one model at a time."""

    stage: Stage = Stage.UNDERSTAND
    requires: tuple[Stage, ...] | None = (Stage.OCR,)

    def setup(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        ctx.resources["client"] = (
            make_llm_client(cfg)
            if cfg.llm.backend == "api"
            else OllamaClient(base_url=cfg.ollama.base_url, timeout_seconds=cfg.ollama.request_timeout_seconds)
        )
        ctx.resources["model"] = cfg.llm.api_model if cfg.llm.backend == "api" else cfg.ollama.understanding_model

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha256 = video.sha256
        cache_dir = cfg.paths.cache / sha256
        out_path = cache_dir / "understanding.json"

        transcript, transcript_quality = _load_transcript(cache_dir)
        ocr_text, used_ocr = _load_ocr_text(cache_dir)
        frames = _load_frames(cache_dir, cfg.understand.max_frames)

        if out_path.exists():
            try:
                UnderstandingDocument.model_validate_json(out_path.read_text(encoding="utf-8"))
                return ProcessOutcome(skipped=True)
            except Exception:  # noqa: BLE001 - corrupt cache -> rebuild
                pass

        result = _understand(
            ctx, transcript_text=transcript, ocr_text=ocr_text,
            transcript_quality=transcript_quality, frames=frames, with_images=True,
        )

        used_images = result["used_images"]
        doc = UnderstandingDocument(
            sha256=sha256,
            source_file=Path(video.path).name,
            model=ctx.resources["model"],
            used_transcript=transcript != "",
            used_ocr=used_ocr,
            used_images=used_images,
            used_frames_count=len(frames) if used_images else 0,
            image_fallback_used=result["image_fallback_used"],
            image_fallback_reason=result["image_fallback_reason"],
            created=datetime.now(timezone.utc).isoformat(),
            understanding=result["understanding"],
        )
        write_json_atomic(out_path, doc.model_dump_json(indent=2))
        UnderstandingDocument.model_validate_json(out_path.read_text(encoding="utf-8"))
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        client: OllamaClient | None = ctx.resources.pop("client", None)
        model = ctx.resources.pop("model", None)
        if client is not None and model:
            client.unload(model, keep_alive=cfg.ollama.unload_keep_alive)  # one GPU model at a time
        import gc

        gc.collect()


def _understand(
    ctx: StageContext,
    *,
    transcript_text: str,
    ocr_text: str,
    transcript_quality: str,
    frames: list[Path],
    with_images: bool,
) -> dict[str, object]:
    """Call VLM; on image-mode failure retry text-only; record fallback."""
    cfg = ctx.cfg
    client: OllamaClient = ctx.resources["client"]
    model: str = ctx.resources["model"]
    schema = ReelUnderstanding.model_json_schema()
    max_retries = cfg.llm.max_retries
    keep_alive = cfg.ollama.keep_alive
    temperature = cfg.llm.temperature

    image_paths = frames if with_images else []
    prompt = build_understanding_prompt(
        transcript_text, ocr_text, transcript_quality, has_images=bool(image_paths)
    )

    def _call(image_list: list[Path], p: str) -> str:
        msgs = _build_messages(prompt, p, image_list)
        return client.chat(
            model, msgs, format_schema=schema, keep_alive=keep_alive, temperature=temperature
        )

    # schema-validated retry, images first
    try:
        understanding = run_with_retries(
            lambda p: _call(image_paths, p), "", ReelUnderstanding, max_retries
        )
        return {
            "understanding": understanding,
            "used_images": bool(image_paths),
            "image_fallback_used": False,
            "image_fallback_reason": None,
        }
    except Exception as img_exc:  # noqa: BLE001
        if not image_paths:
            raise  # text-only mode failed -> stage failed
        # fallback: retry text-only, record it
        reason = f"{type(img_exc).__name__}: {img_exc}"
        understanding = run_with_retries(
            lambda p: _call([], p), "", ReelUnderstanding, max_retries
        )
        return {
            "understanding": understanding,
            "used_images": False,
            "image_fallback_used": True,
            "image_fallback_reason": reason,
        }


def _build_messages(prompt: str, feedback: str, images: list[Path]) -> list[dict[str, object]]:
    user: dict[str, object] = {"role": "user", "content": prompt}
    if images:
        user["images"] = [encode_image_b64(p) for p in images]
    msgs: list[dict[str, object]] = [{"role": "system", "content": _SYSTEM_PROMPT}, user]
    if feedback:
        msgs.append({"role": "user", "content": feedback})
    return msgs


def _load_transcript(cache_dir: Path) -> tuple[str, str]:
    path = cache_dir / "transcript.json"
    if not path.exists():
        return "", "missing"
    try:
        t = Transcript.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return "", "missing"
    text = t.full_text
    quality = "good" if text else "missing"
    return text, quality


def _load_ocr_text(cache_dir: Path) -> tuple[str, bool]:
    path = cache_dir / "ocr.json"
    if not path.exists():
        return "", False
    try:
        doc = OcrDocument.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return "", False
    parts = [doc.merged_text] if doc.merged_text else []
    code = [b.text for f in doc.frames for b in f.blocks if b.likely_code]
    if code:
        parts.append("=== likely code blocks ===\n" + "\n".join(code))
    return "\n".join(parts), True


def _load_frames(cache_dir: Path, max_frames: int) -> list[Path]:
    frames_json = cache_dir / "frames" / "frames.json"
    frames_dir = cache_dir / "frames"
    paths: list[Path] = []
    if frames_json.exists():
        try:
            doc = FramesDocument.model_validate_json(frames_json.read_text(encoding="utf-8"))
            paths = [frames_dir / f.file for f in doc.frames if (frames_dir / f.file).exists()]
        except Exception:  # noqa: BLE001
            paths = sorted(frames_dir.glob("*.jpg"))
    elif frames_dir.exists():
        paths = sorted(frames_dir.glob("*.jpg"))
    return select_frames(paths, max_frames)


# ---------- compare mode ----------

def run_compare_for_video(
    ctx: StageContext, video: Video
) -> tuple[ReelUnderstanding, ReelUnderstanding]:
    """Run text-only and with-frames on the same reel; return (text_only, with_frames)."""
    cfg = ctx.cfg
    cache_dir = cfg.paths.cache / video.sha256
    transcript, tq = _load_transcript(cache_dir)
    ocr_text, _ = _load_ocr_text(cache_dir)
    frames = _load_frames(cache_dir, cfg.understand.max_frames)

    text_only = _understand(
        ctx, transcript_text=transcript, ocr_text=ocr_text,
        transcript_quality=tq, frames=[], with_images=False,
    )["understanding"]
    with_frames = _understand(
        ctx, transcript_text=transcript, ocr_text=ocr_text,
        transcript_quality=tq, frames=frames, with_images=True,
    )["understanding"]
    return text_only, with_frames  # type: ignore[return-value]


register_processor(UnderstandProcessor())
