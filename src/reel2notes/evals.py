from __future__ import annotations

import difflib
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from reel2notes.config import AppConfig
from reel2notes.db import connect, reset_stale_running
from reel2notes.stages.common import free_gpu_memory
from reel2notes.stages.ingest import ingest_inbox
from reel2notes.stages.pipeline import run_all
from reel2notes.stages.transcribe import sha256_file

# ---------- gold set ----------

class GoldCase(BaseModel):
    id: str
    reel_file: str = ""  # filename in gold/reels/ (you drop your saved reel; not scraped)
    expected_key_concepts: list[str] = Field(default_factory=list)  # hand-written
    expected_code: list[str] = Field(default_factory=list)  # hand-written snippets
    language: str | None = None
    notes: str = ""
    curated: bool = False


def load_gold_set(gold_dir: Path) -> list[GoldCase]:
    """Load gold/*.yaml cases (skip `_template*`)."""
    gold_dir = Path(gold_dir)
    cases: list[GoldCase] = []
    if not gold_dir.exists():
        return cases
    for p in sorted(gold_dir.glob("*.yaml")):
        if p.stem.startswith("_"):
            continue
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        cases.append(GoldCase.model_validate(data))
    return cases


# ---------- pure metrics ----------

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().casefold())


def concept_hit_rate(expected: list[str], produced: list[str]) -> float:
    """share of expected key concepts matched by produced (normalized exact/contains). Pure."""
    if not expected:
        return 1.0
    produced_norm = [_norm(p) for p in produced]
    hits = 0
    for e in expected:
        en = _norm(e)
        if any(en == p or en in p or p in en for p in produced_norm if p):
            hits += 1
    return hits / len(expected)


def _norm_code(s: str) -> str:
    return re.sub(r"\s+", "", s.strip())


def ocr_code_similarity(expected_code: list[str], extracted_code: list[str]) -> float:
    """Best-match `difflib` ratio per expected snippet, averaged. Pure.

    No expected -> 1.0. No extracted -> 0.0. Whitespace-insensitive.
    """
    if not expected_code:
        return 1.0
    if not extracted_code:
        return 0.0
    ext = [_norm_code(e) for e in extracted_code if _norm_code(e)]
    scores = []
    for want in expected_code:
        w = _norm_code(want)
        best = max((difflib.SequenceMatcher(None, w, e).ratio() for e in ext), default=0.0)
        scores.append(best)
    return sum(scores) / len(scores)


def produced_concepts(cache_dir: Path) -> list[str]:
    out: list[str] = []
    u = _read_json(cache_dir / "understanding.json")
    if u:
        und = u.get("understanding", {})
        if und.get("topic"):
            out.append(str(und["topic"]))
        for kc in und.get("key_concepts", []) or []:
            if kc.get("name"):
                out.append(str(kc["name"]))
    r = _read_json(cache_dir / "resolution.json")
    if r:
        out += [str(r.get("canonical_title", "")), str(r.get("primary_concept", ""))]
        out += [str(s) for s in r.get("secondary_concepts", []) or []]
    return [x for x in out if x]


def extracted_code(cache_dir: Path) -> list[str]:
    out: list[str] = []
    o = _read_json(cache_dir / "ocr.json")
    if o:
        for f in o.get("frames", []) or []:
            for b in f.get("blocks", []) or []:
                if b.get("likely_code") and b.get("text"):
                    out.append(str(b["text"]))
    u = _read_json(cache_dir / "understanding.json")
    if u:
        for sn in u.get("understanding", {}).get("code_snippets", []) or []:
            if sn.get("code"):
                out.append(str(sn["code"]))
    return out


def _read_json(p: Path) -> dict | None:
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def grounding_score(cache_dir: Path) -> float | None:
    v = _read_json(cache_dir / "verify.json")
    return float(v["grounding_score"]) if v and "grounding_score" in v else None


# ---------- config comparison ----------

def parse_value(s: str) -> object:
    return yaml.safe_load(s)


def set_dotted(cfg: AppConfig, key: str, value: object) -> AppConfig:
    """Set nested `section.key` on a copied AppConfig. Returns new cfg. Pure-ish."""
    cfg = cfg.model_copy(deep=True)
    section, _, subkey = key.partition(".")
    if subkey:
        obj = getattr(cfg, section)
        setattr(obj, subkey, value)
    else:
        setattr(cfg, section, value)
    return cfg


# Named presets requested in Phase 11. Each variant = list of (key, value).
CONFIG_PRESETS: dict[str, list[tuple[str, object]]] = {
    # Whisper model size
    "whisper-medium": [("whisper.model_size", "medium")],
    "whisper-large": [("whisper.model_size", "large-v3")],
    # VLM size
    "vlm-3b": [("ollama.understanding_model", "qwen2.5vl:3b")],
    "vlm-4b": [("ollama.understanding_model", "qwen2.5vl:4b")],
    # writer 8B local vs API deep pass
    "writer-8b-local": [("ollama.writer_model", "llama3.1:8b"), ("write.deep_level_backend", "local")],
    "writer-8b-api-deep": [("ollama.writer_model", "llama3.1:8b"), ("write.deep_level_backend", "api")],
}


def run_config_comparison(
    cfg: AppConfig, cases: list[GoldCase], logger: object, work_dir: Path, gold_reels: Path,
    variants: dict[str, list[tuple[str, object]]],
) -> str:
    """Run `eval-gold` per named variant; render a comparison table."""
    rows: list[str] = [
        "# config comparison", "",
        "| variant | hit_rate | ocr_code_sim | grounding | sec/reel |",
        "|---|---|---|---|---|",
    ]
    for name, overrides in variants.items():
        variant_cfg = cfg
        for key, value in overrides:
            variant_cfg = set_dotted(variant_cfg, key, value)
        report = run_eval(variant_cfg, cases, logger, Path(work_dir) / name, gold_reels)
        rows.append(
            f"| {name} | {report.avg_concept_hit_rate:.3f} | {report.avg_ocr_code_similarity:.3f} | "
            f"{report.avg_grounding_score:.3f} | {report.avg_seconds_per_reel:.2f} |"
        )
    return "\n".join(rows)


# ---------- eval runs ----------

@dataclass
class CaseResult:
    id: str
    sha256: str | None = None
    concept_hit_rate: float = 0.0
    ocr_code_similarity: float = 0.0
    grounding_score: float | None = None
    seconds_per_reel: float = 0.0
    ok: bool = False
    error: str = ""


@dataclass
class EvalReport:
    results: list[CaseResult] = field(default_factory=list)

    @property
    def avg_concept_hit_rate(self) -> float:
        scored = [r.concept_hit_rate for r in self.results if r.ok]
        return sum(scored) / len(scored) if scored else 0.0

    @property
    def avg_ocr_code_similarity(self) -> float:
        scored = [r.ocr_code_similarity for r in self.results if r.ok]
        return sum(scored) / len(scored) if scored else 0.0

    @property
    def avg_grounding_score(self) -> float:
        scored = [r.grounding_score for r in self.results if r.ok and r.grounding_score is not None]
        return sum(scored) / len(scored) if scored else 0.0

    @property
    def avg_seconds_per_reel(self) -> float:
        scored = [r.seconds_per_reel for r in self.results if r.ok]
        return sum(scored) / len(scored) if scored else 0.0

    def render(self, title: str = "gold-set eval") -> str:
        lines = [
            f"# {title}", "",
            "| case | hit_rate | ocr_code_sim | grounding | sec/reel | ok |",
            "|---|---|---|---|---|---|",
        ]
        for r in self.results:
            lines.append(
                f"| {r.id} | {r.concept_hit_rate:.3f} | {r.ocr_code_similarity:.3f} | "
                f"{(r.grounding_score if r.grounding_score is not None else float('nan')):.3f} | "
                f"{r.seconds_per_reel:.2f} | {'yes' if r.ok else 'NO: ' + r.error} |"
            )
        lines += [
            "",
            f"**cases={len(self.results)}**  "
            f"**avg concept hit rate={self.avg_concept_hit_rate:.3f}**  "
            f"**avg OCR code similarity={self.avg_ocr_code_similarity:.3f}**  "
            f"**avg grounding_score={self.avg_grounding_score:.3f}**  "
            f"**avg seconds/reel={self.avg_seconds_per_reel:.2f}**",
        ]
        return "\n".join(lines)


def evaluate_case(case: GoldCase, cache_dir: Path, seconds: float, ok: bool, error: str = "", sha256: str | None = None) -> CaseResult:
    """Score one case from produced cache outputs. Pure-ish."""
    return CaseResult(
        id=case.id, sha256=sha256,
        concept_hit_rate=concept_hit_rate(case.expected_key_concepts, produced_concepts(cache_dir)),
        ocr_code_similarity=ocr_code_similarity(case.expected_code, extracted_code(cache_dir)),
        grounding_score=grounding_score(cache_dir),
        seconds_per_reel=seconds, ok=ok, error=error,
    )


def run_eval(cfg: AppConfig, cases: list[GoldCase], logger: object, work_dir: Path, gold_reels: Path) -> EvalReport:
    """Run `run_all` per gold case in an isolated cache/vault; report metrics. Not re-entrant."""
    report = EvalReport()
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    for case in cases:
        reel = gold_reels / case.reel_file
        if not case.reel_file or not reel.exists():
            report.results.append(CaseResult(id=case.id, ok=False, error="reel not found (drop it in evals/gold/reels/)"))
            continue

        sha = sha256_file(reel)
        case_cfg = cfg.model_copy(deep=True)
        case_dir = work_dir / case.id
        case_cfg.paths.inbox = case_dir / "inbox"
        case_cfg.paths.cache = case_dir / "cache"
        case_cfg.paths.vault = case_dir / "vault"
        case_cfg.paths.database = case_dir / "d.db"
        case_cfg.paths.inbox.mkdir(parents=True, exist_ok=True)
        (case_cfg.paths.inbox / case.reel_file).write_bytes(reel.read_bytes())

        conn: sqlite3.Connection = connect(case_cfg.paths.database)
        started = time.monotonic()
        try:
            reset_stale_running(conn)
            ingest_inbox(case_cfg, conn, logger)
            run_all(case_cfg, conn, logger)
            seconds = time.monotonic() - started
            cache_dir = case_cfg.paths.cache / sha
            # sha in db may differ; find cache dir
            if not cache_dir.exists():
                cache_dir = next(case_cfg.paths.cache.glob("*"), cache_dir)
            report.results.append(evaluate_case(case, cache_dir, seconds, ok=True, sha256=sha))
        except Exception as exc:  # noqa: BLE001
            report.results.append(
                CaseResult(id=case.id, sha256=sha, seconds_per_reel=time.monotonic() - started, ok=False, error=f"{type(exc).__name__}: {exc}")
            )
        finally:
            conn.close()
            free_gpu_memory(logger)

    return report
