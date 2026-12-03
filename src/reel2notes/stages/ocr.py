from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reel2notes.config import AppConfig
from reel2notes.models.artifacts import FrameOcr, FramesDocument, OcrBlock, OcrDocument
from reel2notes.models.job import Stage, Video
from reel2notes.stages.common import write_json_atomic
from reel2notes.stages.pipeline import ProcessOutcome, StageContext, register_processor

# ---------- pure logic ----------

_CODE_KEYWORDS = {
    "def", "class", "return", "if", "elif", "else", "for", "while", "import", "from",
    "function", "const", "let", "var", "fn", "func", "public", "private", "static",
    "void", "int", "str", "string", "bool", "null", "none", "true", "false", "new",
    "try", "except", "catch", "finally", "raise", "throw", "async", "await", "yield",
    "struct", "enum", "impl", "trait", "package", "namespace", "include", "print",
    "select", "insert", "update", "delete", "where", "join", "and", "or", "not",
    "sudo", "apt", "pip", "npm", "git", "docker", "kubectl", "cd", "ls", "mkdir",
}
_CODE_SYMBOLS = set("{}()[];:<>=|&+-*/#@!~^%.,$_\\`\"'")
_OPERATOR_TOKENS = ["=>", "->", "::", "==", "!=", "<=", ">=", "&&", "||", "++", "--", "+=", "-=", ":=", "<<", ">>"]


def symbol_ratio(text: str) -> float:
    """Fraction of non-space chars that are code-ish symbols. Pure."""
    non_space = [c for c in text if not c.isspace()]
    if not non_space:
        return 0.0
    return sum(1 for c in non_space if c in _CODE_SYMBOLS) / len(non_space)


_CODE_SYMBOLS_STR = "".join(sorted(_CODE_SYMBOLS))


def _keyword_hits(text: str) -> int:
    words = {w.strip(_CODE_SYMBOLS_STR).lower() for w in text.split()}
    return sum(1 for w in words if w in _CODE_KEYWORDS)


def likely_code(text: str) -> bool:
    """Heuristic: many symbols, braces, or monospace-style layout. Pure.

    OCR provides no font info, so 'monospace-style layout' is approximated by
    consistent indentation + low prose-word ratio + symbol/brace density.
    """
    if not text.strip():
        return False
    lines = [ln for ln in text.splitlines() if ln.strip()]
    sym = symbol_ratio(text)
    braces = any(c in text for c in "{}[]()<>;") or any(tok in text for tok in _OPERATOR_TOKENS)
    keywords = _keyword_hits(text)
    indented = any(ln[:1].isspace() for ln in lines)
    has_assign_or_call = ("=" in text or "(" in text or "=>" in text or "->" in text)
    prose_words = [w for w in re_words(text) if w.isalpha() and len(w) > 2]

    score = 0.0
    if sym >= 0.18:
        score += 1.0
    elif sym >= 0.10:
        score += 0.5
    if braces:
        score += 1.0
    if keywords >= 1:
        score += 0.75
    if keywords >= 2:
        score += 0.5
    if indented:
        score += 0.25
    if has_assign_or_call:
        score += 0.25
    if prose_words and len(prose_words) <= max(1, len(text.split()) // 3):
        score += 0.25
    return score >= 1.5


def re_words(text: str) -> list[str]:
    word = []
    out = []
    for c in text:
        if c.isalnum() or c == "_":
            word.append(c)
        else:
            if word:
                out.append("".join(word))
                word = []
    if word:
        out.append("".join(word))
    return out


def filter_by_confidence(blocks: list[OcrBlock], min_confidence: float) -> list[OcrBlock]:
    """Drop blocks below `min_confidence`. Pure."""
    return [b for b in blocks if b.confidence >= min_confidence]


def normalize_block_key(text: str) -> str:
    """Whitespace/case-folded key for repeat detection. Pure. Keeps original text."""
    return " ".join(text.split()).casefold()


def merge_repeated_text(frames: list[FrameOcr]) -> str:
    """Merge text repeating across frames; keep first occurrence, order preserved.

    Within a block, line breaks + indentation are preserved. Pure.
    """
    seen: set[str] = set()
    out: list[str] = []
    for frame in frames:
        for block in frame.blocks:
            key = normalize_block_key(block.text)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(block.text.rstrip("\n"))
    return "\n".join(out)


def _block_sort_key(b: OcrBlock) -> tuple[float, float]:
    if not b.bbox:
        return (0.0, 0.0)
    ys = [p[1] for p in b.bbox]
    xs = [p[0] for p in b.bbox]
    return (min(ys), min(xs))


def sort_blocks(blocks: list[OcrBlock]) -> list[OcrBlock]:
    """Reading order: top-to-bottom, then left-to-right. Pure."""
    return sorted(blocks, key=_block_sort_key)


# ---------- OCR engine (lazy, optional deps; one at a time; CPU default) ----------

class OcrEngineError(RuntimeError):
    pass


def _parse_bbox(box: Any) -> list[list[float]]:
    try:
        return [[float(p[0]), float(p[1])] for p in box]
    except Exception:  # noqa: BLE001
        return []


def parse_paddle_result(raw: Any) -> list[OcrBlock]:
    """Parse PaddleOCR output (v2 `[[box,(text,score)],...]`, or v3 OCRResult)."""
    blocks: list[OcrBlock] = []
    if raw is None:
        return blocks

    # PaddleOCR v3 returns OCRResult objects with rec_texts/rec_scores/rec_polys
    if hasattr(raw, "rec_texts") or (isinstance(raw, dict) and "rec_texts" in raw):
        get = (lambda k: raw.get(k)) if isinstance(raw, dict) else (lambda k: getattr(raw, k, None))
        texts = get("rec_texts") or []
        scores = get("rec_scores") or [1.0] * len(texts)
        polys = get("rec_polys") or get("dt_polys") or [[]] * len(texts)
        for i, text in enumerate(texts):
            conf = float(scores[i]) if i < len(scores) else 1.0
            bbox = _parse_bbox(polys[i]) if i < len(polys) else []
            blocks.append(OcrBlock(text=_clean_text(str(text)), confidence=conf, bbox=bbox))
        return blocks

    # PaddleOCR v2 wraps per-image results: [[line, line, ...]] -> unwrap
    items = raw
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], list) and raw[0] and _is_v2_line(raw[0][0]):
        items = raw[0]
    elif isinstance(raw, list) and len(raw) == 1 and raw[0] is None:
        return blocks
    if isinstance(items, list) and items and hasattr(items[0], "rec_texts"):
        return parse_paddle_result(items[0])

    for item in items if isinstance(items, list) else []:
        parsed = _parse_v2_line(item)
        if parsed is not None:
            blocks.append(parsed)
    return blocks


def _is_v2_line(item: Any) -> bool:
    return isinstance(item, (list, tuple)) and len(item) == 2


def _parse_v2_line(item: Any) -> OcrBlock | None:
    try:
        box, rec = item
        text, score = rec
        return OcrBlock(text=_clean_text(str(text)), confidence=float(score), bbox=_parse_bbox(box))
    except Exception:  # noqa: BLE001
        return None


def parse_rapidocr_result(raw: Any) -> list[OcrBlock]:
    """Parse RapidOCR output `[[box, text, score], ...]` (or (result, elapse))."""
    if isinstance(raw, tuple) and len(raw) >= 1:
        raw = raw[0]
    blocks: list[OcrBlock] = []
    for item in raw if isinstance(raw, list) else []:
        try:
            box, text, score = item
            blocks.append(OcrBlock(text=_clean_text(str(text)), confidence=float(score), bbox=_parse_bbox(box)))
        except Exception:  # noqa: BLE001
            continue
    return blocks


def _clean_text(text: str) -> str:
    """Normalize newlines; preserve leading indentation + internal line breaks."""
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip()


def build_ocr_engine(cfg: AppConfig, engine: str) -> Any:
    """Lazily construct an OCR engine. Prefer CPU when GPU memory is contested."""
    ocfg = cfg.ocr
    use_gpu = ocfg.device == "gpu"
    if engine == "paddleocr":
        from paddleocr import PaddleOCR  # optional dependency

        try:
            return PaddleOCR(lang=ocfg.language, use_angle_cls=True, use_gpu=use_gpu, show_log=False)
        except TypeError:
            # PaddleOCR v3 renamed kwargs
            return PaddleOCR(
                lang=ocfg.language,
                use_textline_orientation=True,
                device=("gpu" if use_gpu else "cpu"),
            )
    if engine == "rapidocr":
        try:
            from rapidocr_onnxruntime import RapidOCR  # optional dependency
        except ImportError:
            from rapidocr import RapidOCR  # type: ignore[no-redef]
        return RapidOCR()
    raise OcrEngineError(f"unknown OCR engine {engine!r}")


def run_ocr(engine_obj: Any, engine_name: str, image_path: Path) -> list[OcrBlock]:
    """Run OCR on one image; parse to blocks (confidence unfiltered here)."""
    if engine_name == "paddleocr":
        try:
            raw = engine_obj.ocr(str(image_path), cls=True)
        except TypeError:
            raw = engine_obj.ocr(str(image_path))
        return parse_paddle_result(raw)
    if engine_name == "rapidocr":
        raw = engine_obj(str(image_path))
        return parse_rapidocr_result(raw)
    raise OcrEngineError(f"unknown OCR engine {engine_name!r}")


@dataclass
class OcrProcessor:
    """Stage `ocr`. Requires `frames`. CPU-preferred; one OCR engine at a time."""

    stage: Stage = Stage.OCR
    requires: tuple[Stage, ...] | None = (Stage.FRAMES,)

    def setup(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        ocfg = cfg.ocr
        try:
            engine_obj = build_ocr_engine(cfg, ocfg.engine)
            engine_name = ocfg.engine
        except Exception as exc:  # noqa: BLE001 - fall back
            if not ocfg.fallback_engine or ocfg.fallback_engine == ocfg.engine:
                raise OcrEngineError(f"OCR engine {ocfg.engine!r} failed to start: {exc}") from exc
            engine_obj = build_ocr_engine(cfg, ocfg.fallback_engine)
            engine_name = ocfg.fallback_engine
        ctx.resources["ocr_engine"] = engine_obj
        ctx.resources["ocr_engine_name"] = engine_name

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha256 = video.sha256
        cache_dir = cfg.paths.cache / sha256
        frames_json = cache_dir / "frames" / "frames.json"
        out_path = cache_dir / "ocr.json"

        if out_path.exists():
            try:
                OcrDocument.model_validate_json(out_path.read_text(encoding="utf-8"))
                return ProcessOutcome(skipped=True)
            except Exception:  # noqa: BLE001 - corrupt cache -> rebuild
                pass

        frames_doc = FramesDocument.model_validate_json(frames_json.read_text(encoding="utf-8"))
        engine_obj = ctx.resources["ocr_engine"]
        engine_name = ctx.resources["ocr_engine_name"]
        frames_dir = cache_dir / "frames"
        min_conf = cfg.ocr.min_confidence

        frames_out: list[FrameOcr] = []
        for frame in frames_doc.frames:
            image_path = frames_dir / frame.file
            try:
                raw_blocks = run_ocr(engine_obj, engine_name, image_path)
            except Exception:  # noqa: BLE001 - per-frame fallback to secondary engine
                fallback = cfg.ocr.fallback_engine
                if not fallback or fallback == engine_name:
                    raise
                ctx.resources.pop("ocr_engine", None)  # drop primary; one model at a time
                engine_obj = build_ocr_engine(cfg, fallback)
                engine_name = fallback
                ctx.resources["ocr_engine"] = engine_obj
                ctx.resources["ocr_engine_name"] = engine_name
                raw_blocks = run_ocr(engine_obj, engine_name, image_path)
            blocks = filter_by_confidence(raw_blocks, min_conf)
            blocks = sort_blocks(blocks)
            blocks = [b.model_copy(update={"likely_code": likely_code(b.text)}) for b in blocks]
            frames_out.append(
                FrameOcr(
                    frame_index=frame.index,
                    frame_file=frame.file,
                    timestamp_seconds=frame.timestamp_seconds,
                    blocks=blocks,
                )
            )

        doc = OcrDocument(
            sha256=sha256,
            engine=engine_name,
            min_confidence=min_conf,
            created=datetime.now(timezone.utc).isoformat(),
            frames=frames_out,
            merged_text=merge_repeated_text(frames_out),
        )
        write_json_atomic(out_path, doc.model_dump_json(indent=2))
        OcrDocument.model_validate_json(out_path.read_text(encoding="utf-8"))
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        # release OCR engine; OCR runs on CPU by default. One model at a time.
        ctx.resources.pop("ocr_engine", None)
        import gc

        gc.collect()


register_processor(OcrProcessor())
