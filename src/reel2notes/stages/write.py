from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from string import Template

import yaml

from reel2notes.config import AppConfig
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.llm.validate import run_with_retries
from reel2notes.models.job import Stage, Video
from reel2notes.models.note import NoteFrontmatter, StudyNote
from reel2notes.models.transcript import Transcript
from reel2notes.stages.common import (
    free_gpu_memory,
    write_json_atomic,
    write_text_atomic,
)
from reel2notes.stages.pipeline import ProcessOutcome, StageContext, register_processor

_SYSTEM_PROMPT = """\
You write concise study notes from tech reel transcripts. Rules:
- NEVER invent facts. Every claim in summary, key_points, and (when
  example_from_reel is true) example must be supported by the transcript.
- The transcript may contain speech-to-text errors; interpret conservatively.
- If you add background knowledge not stated in the reel, put it ONLY in
  background_knowledge (empty list if none) and never blend it into
  summary/key_points.
- example: one example; set example_from_reel=true if it comes from the reel,
  false if you constructed it. Never fabricate quotes or sources.
- Output ONLY a single JSON object matching the required schema. No prose.
"""

_NOTE_TEMPLATE_PATH = Path(__file__).parent.parent / "templates" / "note.md.tmpl"


def slugify(text: str, max_length: int = 80) -> str:
    """URL/filename-safe slug. Pure logic."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip("-")
    return slug or "untitled"


def choose_slug(stem: str, sha256: str, taken: set[str]) -> str:
    """Slug from source filename; append sha256[:8] on collision. Pure logic."""
    base = slugify(stem)
    if base not in taken:
        return base
    return f"{base}-{sha256[:8]}"


def render_frontmatter(fm: NoteFrontmatter) -> str:
    """Obsidian-compatible YAML frontmatter block (without --- fences)."""
    return yaml.safe_dump(fm.model_dump(mode="json"), sort_keys=False, allow_unicode=True).strip()


def _render_bullets(items: list[str]) -> str:
    if not items:
        return "- _None._"
    return "\n".join(f"- {item.strip()}" for item in items)


def render_note_markdown(template: str, note: StudyNote, fm: NoteFrontmatter) -> str:
    """Render the note template (single-pass substitution). Pure logic."""
    example_note = (
        "_Example taken from the reel._"
        if note.example_from_reel
        else "_Example constructed by the model; not stated in the reel._"
    )
    background = (
        _render_bullets(note.background_knowledge)
        if note.background_knowledge
        else "- _None added; everything above is based on the reel._"
    )
    return Template(template).safe_substitute(
        frontmatter=render_frontmatter(fm),
        title=fm.title,
        summary=note.summary.strip(),
        key_points=_render_bullets(note.key_points),
        example=note.example.strip(),
        example_note=example_note,
        background_knowledge=background,
    )


def build_note_prompt(transcript: Transcript) -> str:
    """Build the user prompt: full transcript with timestamps. Pure logic."""
    lines = [
        "Write a concise study note for this tech reel.",
        f"Source file: {transcript.source_file}",
        f"Detected language: {transcript.language or 'unknown'}",
        "",
        "Transcript segments (start-end seconds, text):",
    ]
    for seg in transcript.segments:
        lines.append(f"[{seg.start:.2f}-{seg.end:.2f}] {seg.text}")
    lines.append("")
    lines.append(
        "Return ONLY JSON with keys: topic, summary, key_points (list), example, "
        "example_from_reel (bool), background_knowledge (list, empty if none)."
    )
    return "\n".join(lines)


def find_transcripts(cache: Path) -> list[Path]:
    """All cached transcript.json files, sorted. Pure logic."""
    cache = Path(cache)
    if not cache.exists():
        return []
    return sorted(cache.glob("*/transcript.json"))


def generate_note(client: OllamaClient, cfg: AppConfig, transcript: Transcript) -> StudyNote:
    """Schema-validated LLM call with up to cfg.llm.max_retries retries."""
    schema = StudyNote.model_json_schema()
    return run_with_retries(
        lambda p: client.generate(
            model=cfg.ollama.writer_model,
            prompt=p,
            system=_SYSTEM_PROMPT,
            format_schema=schema,
            temperature=cfg.llm.temperature,
            keep_alive=cfg.ollama.keep_alive,
        ),
        build_note_prompt(transcript),
        StudyNote,
        cfg.llm.max_retries,
    )


@dataclass
class WriteProcessor:
    """Stage `write`. Same behavior as Phase 1 `write` stage."""

    stage: Stage = Stage.WRITE
    # keep Phase-1 semantics: write requires transcribe, not the newly
    # inserted frames/ocr stages (run --all still orders transcribe→frames→ocr→write)
    requires: tuple[Stage, ...] | None = (Stage.TRANSCRIBE,)

    def setup(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        cfg.paths.vault.mkdir(parents=True, exist_ok=True)
        ctx.resources["template"] = _NOTE_TEMPLATE_PATH.read_text(encoding="utf-8")
        ctx.resources["client"] = OllamaClient(
            base_url=cfg.ollama.base_url, timeout_seconds=cfg.ollama.request_timeout_seconds
        )
        ctx.resources["taken"] = {p.stem for p in cfg.paths.vault.glob("*.md")}

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha256 = video.sha256
        transcript_path = cfg.paths.cache / sha256 / "transcript.json"
        transcript = Transcript.model_validate_json(transcript_path.read_text(encoding="utf-8"))

        note = generate_note(ctx.resources["client"], cfg, transcript)

        taken: set[str] = ctx.resources["taken"]
        source_stem = Path(transcript.source_file).stem
        slug = choose_slug(source_stem, sha256, taken)
        output_path = cfg.paths.vault / f"{slug}.md"

        fm = NoteFrontmatter(
            title=note.topic,
            source_file=transcript.source_file,
            sha256=sha256,
            created=datetime.now(timezone.utc).isoformat(),
            status="draft",
        )
        markdown = render_note_markdown(ctx.resources["template"], note, fm)
        write_text_atomic(output_path, markdown)
        write_json_atomic(cfg.paths.cache / sha256 / "note.json", note.model_dump_json(indent=2))
        write_text_atomic(cfg.paths.cache / sha256 / "note.md", markdown)
        taken.add(slug)
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        cfg = ctx.cfg
        client: OllamaClient | None = ctx.resources.pop("client", None)
        if client is not None:
            # Unload the Ollama writer model: keep_alive=0. One GPU model at a time.
            client.unload(cfg.ollama.writer_model, keep_alive=cfg.ollama.unload_keep_alive)
        free_gpu_memory(ctx.logger)


register_processor(WriteProcessor())
