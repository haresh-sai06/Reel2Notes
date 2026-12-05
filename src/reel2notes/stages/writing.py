from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from reel2notes.config import AppConfig
from reel2notes.db import mark_failed, mark_running, mark_succeeded, select_runnable
from reel2notes.llm import make_llm_client
from reel2notes.llm.api_client import ApiChatClient
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.models.artifacts import OcrDocument
from reel2notes.models.job import Stage, Video
from reel2notes.models.note import NoteFrontmatter
from reel2notes.models.resolution import ResolutionDocument
from reel2notes.models.transcript import Transcript
from reel2notes.models.understanding import UnderstandingDocument
from reel2notes.models.writing import BeginnerNote, DeepNote, IntermediateNote
from reel2notes.stages.common import StageResult, free_gpu_memory, stage_span, write_text_atomic
from reel2notes.stages.pipeline import active_order, requires_of
from reel2notes.stages.prompt_version import prompt_versions
from reel2notes.stages.write import render_frontmatter, slugify

_TEMPLATES_DIR = Path(__file__).parent.parent / "templates"

_LEVEL_TEMPLATES = {
    "beginner": "beginner.md.j2",
    "intermediate": "intermediate.md.j2",
    "deep": "deep.md.j2",
}
_PROMPT_TEMPLATES = {
    "beginner": "beginner.prompt.j2",
    "intermediate": "intermediate.prompt.j2",
    "deep": "deep.prompt.j2",
}
_SCHEMAS = {"beginner": BeginnerNote, "intermediate": IntermediateNote, "deep": DeepNote}


def _jinja() -> Environment:
    return Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), undefined=StrictUndefined, autoescape=False)


# ---------- pure-ish rendering ----------

def render_level(level: str, note: object, *, env: Environment | None = None) -> str:
    """Render one level template. `note` is the level pydantic model."""
    env = env or _jinja()
    return env.get_template(_LEVEL_TEMPLATES[level]).render(note=note).strip()


def build_prompt(level: str, context: dict[str, object], *, env: Environment | None = None) -> str:
    """Render one level prompt template (Jinja). Pure given context."""
    env = env or _jinja()
    return env.get_template(_PROMPT_TEMPLATES[level]).render(**context)


def render_note_markdown(
    title: str, fm: NoteFrontmatter, beginner: BeginnerNote | None, intermediate: IntermediateNote | None,
    deep: DeepNote, *, env: Environment | None = None,
) -> str:
    """Render levels + frontmatter into one Obsidian note. Pure-ish."""
    env = env or _jinja()
    return env.get_template("note.md.j2").render(
        title=title,
        frontmatter=render_frontmatter(fm),
        beginner=render_level("beginner", beginner, env=env) if beginner is not None else "",
        intermediate=render_level("intermediate", intermediate, env=env) if intermediate is not None else "",
        deep=render_level("deep", deep, env=env),
    ).strip() + "\n"


# ---------- inputs ----------

@dataclass
class _WriteInputs:
    video: Video
    sha256: str
    source_file: str
    transcript_text: str
    ocr_text: str
    understanding_json: str
    resolution_json: str
    primary: str
    canonical: str
    title: str
    merge: bool
    existing_note: str | None
    existing_note_path: Path | None
    target_note: str | None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _load_inputs(cfg: AppConfig, video: Video) -> _WriteInputs:
    sha = video.sha256
    cache_dir = cfg.paths.cache / sha
    transcript_text = ""
    source_file = Path(video.path).name
    tp = cache_dir / "transcript.json"
    if tp.exists():
        try:
            t = Transcript.model_validate_json(tp.read_text(encoding="utf-8"))
            transcript_text = t.full_text
            source_file = t.source_file
        except Exception:  # noqa: BLE001
            pass

    ocr_text = ""
    op = cache_dir / "ocr.json"
    if op.exists():
        try:
            ocr_text = OcrDocument.model_validate_json(op.read_text(encoding="utf-8")).merged_text
        except Exception:  # noqa: BLE001
            pass

    understanding_json = _read(cache_dir / "understanding.json")
    resolution_json = _read(cache_dir / "resolution.json")

    primary = slugify(source_file.rsplit(".", 1)[0])
    canonical = ""
    title = primary
    merge = False
    target_note: str | None = None

    # pull a title from understanding if present
    if understanding_json:
        try:
            u = UnderstandingDocument.model_validate_json(understanding_json).understanding
            title = u.topic or title
            if u.key_concepts:
                primary = u.key_concepts[0].name
                canonical = u.key_concepts[0].name
        except Exception:  # noqa: BLE001
            pass

    if resolution_json:
        try:
            r = ResolutionDocument.model_validate_json(resolution_json)
            primary = r.primary_concept or primary
            canonical = r.canonical_title or canonical
            title = r.canonical_title or title
            merge = r.action == "merge"
            target_note = r.target_note
        except Exception:  # noqa: BLE001
            pass

    existing_note: str | None = None
    existing_note_path: Path | None = None
    if merge and target_note:
        candidate = cfg.paths.vault / f"{target_note}.md"
        if candidate.exists():
            existing_note = candidate.read_text(encoding="utf-8")
            existing_note_path = candidate

    return _WriteInputs(
        video=video, sha256=sha, source_file=source_file, transcript_text=transcript_text,
        ocr_text=ocr_text, understanding_json=understanding_json, resolution_json=resolution_json,
        primary=primary, canonical=canonical, title=title, merge=merge,
        existing_note=existing_note, existing_note_path=existing_note_path, target_note=target_note,
    )


def _prompt_context(inp: _WriteInputs) -> dict[str, object]:
    return {
        "primary": inp.primary,
        "canonical": inp.canonical or inp.primary,
        "understanding_json": inp.understanding_json or "(none)",
        "ocr_text": inp.ocr_text or "(none)",
        "transcript_text": inp.transcript_text or "(no transcript)",
        "resolution_json": inp.resolution_json or "(none)",
        "existing_note": inp.existing_note,
        "merge": inp.merge,
    }


# ---------- LLM ----------

def _generate_level_local(
    client: OllamaClient, cfg: AppConfig, model: str, level: str, inp: _WriteInputs
) -> object:
    schema = _SCHEMAS[level]
    prompt = build_prompt(level, _prompt_context(inp))
    return client.chat_validated(
        model, [{"role": "user", "content": prompt}], schema,  # type: ignore[arg-type]
        max_retries=cfg.llm.max_retries,
        format_schema=schema.model_json_schema(),
        keep_alive=cfg.ollama.keep_alive,
        temperature=cfg.llm.temperature,
    )


def _generate_level_api(client: ApiChatClient, cfg: AppConfig, level: str, inp: _WriteInputs) -> object:
    schema = _SCHEMAS[level]
    prompt = build_prompt(level, _prompt_context(inp))
    # only the deep-level prompt is sent to the API model
    return client.chat_validated(
        [{"role": "user", "content": prompt}], schema,  # type: ignore[arg-type]
        max_retries=cfg.llm.max_retries, temperature=cfg.llm.temperature,
    )


# ---------- custom sequenced stage ----------

def run_write_stage(
    cfg: AppConfig, conn: sqlite3.Connection, logger: object,
    *, max_attempts: int | None = None, only_sha256: str | None = None,
    sleep: Callable[[float], None] = time.sleep,  # noqa: ARG001
) -> StageResult:
    stage = Stage.WRITE
    result = StageResult(stage=str(stage))
    info = getattr(logger, "info", None)
    warning = getattr(logger, "warning", None)

    max_attempts = max_attempts if max_attempts is not None else cfg.stages.max_attempts
    wcfg = cfg.write
    writer = cfg.ollama.writer_model
    api_deep = wcfg.deep_level_backend == "api"

    order = active_order()
    requires = requires_of(stage, order)

    with stage_span(logger, stage):
        runnable = select_runnable(conn, stage, requires, max_attempts, only_sha256)
        if not runnable:
            if callable(info):
                info("nothing_to_do", stage=str(stage))
            return result

        for v in runnable:
            mark_running(conn, v.sha256, stage)

        cache = cfg.paths.cache
        cfg.paths.vault.mkdir(parents=True, exist_ok=True)

        # gather inputs once
        inputs = [_load_inputs(cfg, v) for v in runnable]
        failed: set[str] = set()
        beginners: dict[str, BeginnerNote] = {}
        intermediates: dict[str, IntermediateNote] = {}
        deeps: dict[str, DeepNote] = {}

        client = (
            make_llm_client(cfg)
            if cfg.llm.backend == "api"
            else OllamaClient(base_url=cfg.ollama.base_url, timeout_seconds=cfg.ollama.request_timeout_seconds)
        )

        def _fail(video: Video, exc: Exception) -> None:
            reason = f"{type(exc).__name__}: {exc}"
            try:
                mark_failed(conn, video.sha256, stage, error=reason)
            except Exception:  # noqa: BLE001
                pass
            failed.add(video.sha256)
            result.failed += 1
            if callable(warning):
                warning("job_failed", stage=str(stage), sha256=video.sha256, source_file=video.path, reason=reason)

        # ---- local writer pass: beginner + intermediate (+ deep if local) ----
        single_deep = wcfg.single_deep_only
        try:
            for inp in inputs:
                if inp.sha256 in failed:
                    continue
                try:
                    if not single_deep:
                        beginners[inp.sha256] = _generate_level_local(client, cfg, writer, "beginner", inp)  # type: ignore[assignment]
                        intermediates[inp.sha256] = _generate_level_local(client, cfg, writer, "intermediate", inp)  # type: ignore[assignment]
                    if not api_deep:
                        deeps[inp.sha256] = _generate_level_local(client, cfg, writer, "deep", inp)  # type: ignore[assignment]
                except Exception as exc:  # noqa: BLE001
                    _fail(inp.video, exc)
        finally:
            client.unload(writer, keep_alive=cfg.ollama.unload_keep_alive)  # unload local writer
            free_gpu_memory(logger)

        # ---- api deep pass (only deep-level prompt; local writer already unloaded) ----
        if api_deep:
            api = ApiChatClient(
                base_url=wcfg.api_base_url, model=wcfg.api_model,
                api_key_env=wcfg.api_key_env, timeout_seconds=cfg.ollama.request_timeout_seconds,
            )
            for inp in inputs:
                if inp.sha256 in failed:
                    continue
                try:
                    deeps[inp.sha256] = _generate_level_api(api, cfg, "deep", inp)  # type: ignore[assignment]
                except Exception as exc:  # noqa: BLE001
                    _fail(inp.video, exc)

        # ---- render + write notes ----
        for inp in inputs:
            sha = inp.sha256
            if sha in failed:
                continue
            if sha not in deeps or (not single_deep and (sha not in beginners or sha not in intermediates)):
                _fail(inp.video, RuntimeError("missing a level output"))
                continue
            try:
                beginner = beginners.get(sha)
                intermediate = intermediates.get(sha)
                deep = deeps[sha]

                if inp.merge and inp.target_note:
                    slug = inp.target_note
                else:
                    slug = inp.target_note or slugify(inp.title)
                output_path = cfg.paths.vault / f"{slug}.md"

                title = inp.title or slug
                fm = NoteFrontmatter(
                    title=title, source_file=inp.source_file, sha256=sha,
                    created=datetime.now(timezone.utc).isoformat(), status="draft",
                    prompt_versions=prompt_versions(),  # sha256 of each prompt file
                )
                markdown = render_note_markdown(title, fm, beginner, intermediate, deep)

                # MERGE safeguard: back up existing, never delete content silently
                if inp.merge and inp.existing_note_path is not None and inp.existing_note_path.exists():
                    backup = inp.existing_note_path.with_suffix(".md.pre-merge.bak")
                    backup.write_text(inp.existing_note or "", encoding="utf-8")

                write_text_atomic(output_path, markdown)

                # cache rendered + validated level outputs keyed by sha256
                write_dir = cache / sha / "write"
                write_dir.mkdir(parents=True, exist_ok=True)
                for level, model in (("beginner", beginner), ("intermediate", intermediate), ("deep", deep)):
                    if model is not None:
                        (write_dir / f"{level}.json").write_text(
                            model.model_dump_json(indent=2), encoding="utf-8"  # type: ignore[attr-defined]
                        )
                (write_dir / "note.md").write_text(markdown, encoding="utf-8")
                (cache / sha / "note.md").write_text(markdown, encoding="utf-8")

                mark_succeeded(conn, sha, stage)
                result.processed += 1
                if callable(info):
                    info("job_succeeded", stage=str(stage), sha256=sha, source_file=inp.source_file,
                         output_path=str(output_path), merge=inp.merge)
            except Exception as exc:  # noqa: BLE001
                _fail(inp.video, exc)

    return result
