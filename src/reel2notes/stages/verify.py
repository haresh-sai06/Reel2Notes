from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from reel2notes.config import AppConfig
from reel2notes.llm import make_llm_client
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.models.artifacts import OcrDocument
from reel2notes.models.job import Stage, Video
from reel2notes.models.transcript import Transcript
from reel2notes.models.verify import VerifyDocument, VerifyIssue, VerifyOutput
from reel2notes.stages.common import write_json_atomic, write_text_atomic
from reel2notes.stages.pipeline import ProcessOutcome, StageContext, register_processor

_SYSTEM = """\
You are a strict fact-checking verifier with FRESH context. You are NOT the
writer; you have no access to the writer's reasoning. Verify the generated
study note ONLY against the provided reel evidence (transcript, OCR,
understanding). Rules:
- Report issues; do NOT rewrite the note. Only flag.
- issue type: unsupported_claim (claim not supported by evidence),
  contradicts_reel (contradicts transcript/OCR), likely_factual_error
  (factually wrong per evidence/general knowledge), missing_important_point
  (important reel content omitted).
- severity: low | medium | high.
- sentence: the EXACT sentence from the note (verbatim).
- Focus on paragraphs tagged [reel]; flag [background] claims only if they are
  likely factual errors. `[background]` added-by-model content is allowed but
  must not be presented as coming from the reel.
- Output ONLY JSON {"issues": [...]}. Empty list if nothing found.
"""

# issue types that mean a [reel] sentence is NOT confirmed supported
UNSUPPORTED_TYPES = frozenset({"unsupported_claim", "contradicts_reel", "likely_factual_error"})

_REEL_TAG = "[reel]"
_NEEDS_CHECK = "[needs-check]"

# ---------- pure logic ----------

def split_sentences(text: str) -> list[str]:
    """Split into sentences (on .,!,? boundaries + newlines). Pure."""
    cleaned = re.sub(r"\s+", " ", text.strip())
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])", cleaned)
    return [p.strip() for p in parts if p.strip()]


def _norm(sentence: str) -> str:
    s = sentence.strip()
    for tag in (_REEL_TAG, _NEEDS_CHECK, "[background]"):
        s = s.replace(tag, "").strip()
    return re.sub(r"\s+", " ", s).strip().strip("*").strip()


def extract_reel_sentences(note_md: str) -> list[str]:
    """Sentences from `[reel]`-tagged paragraphs in the note. Pure."""
    reel_sentences: list[str] = []
    for line in note_md.splitlines():
        if _REEL_TAG in line:
            for block in _reel_blocks(line):
                for sentence in split_sentences(block):
                    reel_sentences.append(sentence)
    return reel_sentences


def _reel_blocks(line: str) -> list[str]:
    """Text following each [reel] tag in a line."""
    out = []
    for part in line.split(_REEL_TAG)[1:]:
        text = part.strip()
        # stop at start of another tag
        text = text.split("[background]")[0].split(_REEL_TAG)[0].strip()
        text = re.sub(r"^\d+\.\s*", "", text)  # list numbering
        text = re.sub(r"^-\s*", "", text)
        if text:
            out.append(text)
    return out


def issue_flags_reel_sentence(issue: VerifyIssue, reel_sentence: str) -> bool:
    """Issue matches exactly this [reel] sentence (normalized). Pure."""
    return _norm(issue.sentence) == _norm(reel_sentence) and issue.type in UNSUPPORTED_TYPES


def compute_grounding_score(reel_sentences: list[str], issues: list[VerifyIssue]) -> tuple[float, int, int]:
    """share of [reel]-tagged sentences confirmed supported. Pure.

    Returns (score, total, confirmed). A [reel] sentence is 'not confirmed' if
    an issue of an unsupported type matches its exact text. missing_important_
    point doesn't reduce grounding. No reel sentences -> 1.0.
    """
    total = len(reel_sentences)
    if total == 0:
        return 1.0, 0, 0
    flagged = {
        _norm(s) for s in reel_sentences
        if any(issue_flags_reel_sentence(i, s) for i in issues)
    }
    confirmed = total - len(flagged)
    return confirmed / total, total, confirmed


def apply_issues_to_note(note_md: str, issues: list[VerifyIssue], *, needs_review: bool) -> str:
    """Add `[needs-check]` to low-severity flagged sentences; add top Review
    callout + `status: needs_review`. Never alter/remove original text. Pure."""
    out = note_md

    # inline [needs-check] for low severity
    for issue in issues:
        if issue.severity == "low":
            out = _mark_sentence(out, issue.sentence)

    # parse frontmatter, update status
    body = out
    fm_block = ""
    status_line = f"status: {'needs_review' if needs_review else 'draft'}"
    if out.startswith("---"):
        parts = out.split("---", 2)
        if len(parts) >= 3:
            fm_block = parts[1]
            body = parts[2]
            fm = yaml.safe_load(fm_block) or {}
            if isinstance(fm, dict):
                fm["status"] = "needs_review" if needs_review else fm.get("status", "draft")
                fm_block = "\n" + yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip() + "\n"
            out = "---" + fm_block + "---" + body

    if needs_review:
        callout = _review_callout(issues)
        # insert at top of body, after frontmatter
        if out.startswith("---"):
            parts = out.split("---", 2)
            out = "---" + parts[1] + "---\n\n" + callout + "\n\n" + parts[2].lstrip("\n")
        else:
            out = callout + "\n\n" + out
    return out


def _mark_sentence(note_md: str, sentence: str) -> str:
    """Append [needs-check] to the matching sentence, preserving text. Pure."""
    target = _norm(sentence)
    if not target or _NEEDS_CHECK in sentence:
        return note_md
    lines = note_md.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if _norm(line) == target or target in _norm(line):
            if _NEEDS_CHECK not in line:
                stripped = line.rstrip("\n")
                nl = "\n" if line.endswith("\n") else ""
                lines[i] = f"{stripped} {_NEEDS_CHECK}{nl}"
            return "".join(lines)
    return note_md


def _review_callout(issues: list[VerifyIssue]) -> str:
    highs = [i for i in issues if i.severity == "high"]
    lines = ["> [!warning] Review needed", ">", f"> {len(highs)} high-severity issue(s) found by verification:"]
    for i in highs[:10]:
        lines.append(f"> - ({i.type}) {i.sentence}")
    return "\n".join(lines)


# ---------- processor ----------

@dataclass
class VerifyProcessor:
    """Stage `verify`. Fresh-context verifier; no writer reasoning; no silent rewrites."""

    stage: Stage = Stage.VERIFY
    requires: tuple[Stage, ...] | None = (Stage.WRITE,)

    def setup(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        ctx.resources["client"] = (
            make_llm_client(cfg)
            if cfg.llm.backend == "api"
            else OllamaClient(base_url=cfg.ollama.base_url, timeout_seconds=cfg.ollama.request_timeout_seconds)
        )
        ctx.resources["model"] = cfg.llm.api_model if cfg.llm.backend == "api" else cfg.ollama.verify_model

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha = video.sha256
        cache_dir = cfg.paths.cache / sha
        note_path = cache_dir / "note.md"
        note_md = note_path.read_text(encoding="utf-8") if note_path.exists() else ""

        # reel evidence ONLY (transcript + OCR + understanding) + generated note; fresh messages
        transcript_text = _transcript_text(cache_dir)
        ocr_text = _ocr_text(cache_dir)
        understanding_json = _read(cache_dir / "understanding.json")

        evidence = (
            f"=== TRANSCRIPT ===\n{transcript_text}\n\n"
            f"=== OCR ===\n{ocr_text}\n\n"
            f"=== UNDERSTANDING ===\n{understanding_json}\n"
        )
        user = f"=== GENERATED NOTE ===\n{note_md}\n\n=== REEL EVIDENCE ===\n{evidence}"
        messages = [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user},
        ]
        # NOTE: no writer messages / no writer reasoning passed. Fresh context.

        client: OllamaClient = ctx.resources["client"]
        model: str = ctx.resources["model"]
        schema = VerifyOutput.model_json_schema()
        output: VerifyOutput = client.chat_validated(  # schema-validated + retry
            model, messages, VerifyOutput,
            max_retries=cfg.llm.max_retries, format_schema=schema,
            keep_alive=cfg.ollama.keep_alive, temperature=cfg.llm.temperature,
        )
        issues = output.issues

        reel_sentences = extract_reel_sentences(note_md)
        grounding, total, confirmed = compute_grounding_score(reel_sentences, issues)
        needs_review = any(i.severity == "high" for i in issues)
        status = "needs_review" if needs_review else "ok"

        verified_md = apply_issues_to_note(note_md, issues, needs_review=needs_review)
        # write back (only markers/callout/status added; original text preserved)
        write_text_atomic(note_path, verified_md)
        write_text_atomic(cache_dir / "write" / "note.verified.md", verified_md)
        _update_vault_note(cfg, cache_dir, verified_md, sha, note_md)

        doc = VerifyDocument(
            sha256=sha, model=model, issues=issues, grounding_score=grounding,
            reel_sentence_count=total, confirmed_reel_sentences=confirmed, status=status,
            created=datetime.now(timezone.utc).isoformat(),
        )
        out_path = cache_dir / "verify.json"
        write_json_atomic(out_path, doc.model_dump_json(indent=2))
        VerifyDocument.model_validate_json(out_path.read_text(encoding="utf-8"))
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        client: OllamaClient | None = ctx.resources.pop("client", None)
        model = ctx.resources.pop("model", None)
        if client is not None and model:
            client.unload(model, keep_alive=cfg.ollama.unload_keep_alive)
        import gc

        gc.collect()


def _update_vault_note(cfg: AppConfig, cache_dir: Path, verified_md: str, sha: str, original: str) -> None:
    """Write verified note back to the vault location (matching stem) if found."""
    vault = cfg.paths.vault
    if not vault.exists():
        return
    # find vault note whose original content matches (or stem match); best-effort
    for md in vault.glob("*.md"):
        try:
            if md.read_text(encoding="utf-8") == original:
                write_text_atomic(md, verified_md)
                return
        except OSError:
            continue


def _transcript_text(cache_dir: Path) -> str:
    p = cache_dir / "transcript.json"
    if not p.exists():
        return ""
    try:
        return Transcript.model_validate_json(p.read_text(encoding="utf-8")).full_text
    except Exception:  # noqa: BLE001
        return ""


def _ocr_text(cache_dir: Path) -> str:
    p = cache_dir / "ocr.json"
    if not p.exists():
        return ""
    try:
        return OcrDocument.model_validate_json(p.read_text(encoding="utf-8")).merged_text
    except Exception:  # noqa: BLE001
        return ""


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


register_processor(VerifyProcessor())
