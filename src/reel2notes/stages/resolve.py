from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

from reel2notes.config import AppConfig
from reel2notes.db import mark_failed, mark_running, mark_succeeded, select_runnable
from reel2notes.llm import effective_embedding_model, make_llm_client
from reel2notes.llm.ollama_client import OllamaClient
from reel2notes.llm.validate import run_with_retries
from reel2notes.models.job import Stage, Video
from reel2notes.models.resolution import (
    CanonicalTitle,
    Concept,
    ConceptSet,
    Prerequisite,
    ResolutionDocument,
    ResolutionOutput,
)
from reel2notes.models.understanding import ReelUnderstanding, UnderstandingDocument
from reel2notes.stages.common import StageResult, free_gpu_memory, stage_span, write_json_atomic
from reel2notes.stages.concept_index import ConceptMatch, FlatNumpyIndex
from reel2notes.stages.pipeline import (
    PROCESSORS,
    ProcessOutcome,
    StageContext,
    active_order,
    register_processor,
    requires_of,
)
from reel2notes.stages.write import slugify

_CANON_SYSTEM = """\
You normalize a concept name to a canonical title. Use a well-known,
concise canonical name (e.g. "KV cache", "CAP theorem"). Output ONLY JSON
{"canonical_title": "..."}. Do not invent facts; keep meaning."""

_DECISION_SYSTEM = """\
You resolve whether a concept is the SAME as, RELATED to, or NEW versus
existing notes. Use ONLY provided inputs. Rules:
- decision: "same" (same concept already exists), "related" (distinct but
  links to an existing note), or "new" (no good match).
- one-line `reason`. `target_note` = existing note name for same/related.
- prerequisites: ordered list (most foundational first), MAX 6, each
  {name, why}; do not invent; only prerequisites implied by the inputs.
- Output ONLY the required JSON. No prose."""


# ---------- pure logic ----------

def extract_concepts(u: ReelUnderstanding, max_secondary: int = 3) -> ConceptSet:
    """Primary = first key_concept (else topic); up to `max_secondary` secondaries. Pure."""
    concepts = list(u.key_concepts)
    if concepts:
        primary = Concept(name=concepts[0].name, summary=concepts[0].explanation_from_reel, origin="primary")
        secondary = [
            Concept(name=c.name, summary=c.explanation_from_reel, origin="secondary")
            for c in concepts[1 : 1 + max_secondary]
        ]
    else:
        primary = Concept(name=u.topic, summary=u.one_line_summary, origin="primary")
        secondary = []
    return ConceptSet(primary=primary, secondary=secondary)


def concept_embedding_text(title: str, summary: str) -> str:
    """Embedding input: concept title + one-line summary. Pure."""
    return f"{title.strip()}\n{summary.strip()}".strip()


def action_for_decision(decision: str) -> str:
    """same->merge, related->link_only, new->create. Pure."""
    return {"same": "merge", "related": "link_only", "new": "create"}.get(decision, "create")


def order_prerequisites(prereqs: list[Prerequisite], max_prerequisites: int = 6) -> list[Prerequisite]:
    """Stable order preserved (LLM-provided order); truncate to max. Pure."""
    return list(prereqs)[:max_prerequisites]


def mark_prereqs_in_vault(
    prereqs: list[Prerequisite], vault_names: set[str], known_concepts: set[str]
) -> list[Prerequisite]:
    """Set exists_in_vault by normalized name match. Pure."""
    haystack = {n.casefold() for n in vault_names} | {n.casefold() for n in known_concepts}
    out: list[Prerequisite] = []
    for p in prereqs:
        exists = p.name.casefold() in haystack or slugify(p.name) in {slugify(n) for n in haystack}
        out.append(p.model_copy(update={"exists_in_vault": bool(exists)}))
    return out


def scan_vault_names(vault: Path) -> set[str]:
    """Vault note names: filename stems + frontmatter `title`. """
    names: set[str] = set()
    vault = Path(vault)
    if not vault.exists():
        return names
    for md in vault.glob("*.md"):
        names.add(md.stem)
        try:
            text = md.read_text(encoding="utf-8")
        except OSError:
            continue
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                try:
                    fm = yaml.safe_load(parts[1]) or {}
                    if isinstance(fm, dict) and fm.get("title"):
                        names.add(str(fm["title"]))
                except yaml.YAMLError:
                    pass
    return names


# ---------- LLM helpers ----------

def canonicalize_title(
    client: OllamaClient, model: str, concept_name: str, summary: str,
    *, max_retries: int, temperature: float, keep_alive: str | int,
) -> str:
    """LLM-normalized canonical title; schema-validated + retry."""
    prompt = (
        f"Concept name: {concept_name}\n"
        f"One-line summary: {summary}\n"
        'Return JSON {"canonical_title": "..."}.'
    )

    def _call(p: str) -> str:
        msgs = [
            {"role": "system", "content": _CANON_SYSTEM},
            {"role": "user", "content": prompt + (f"\n\n{p}" if p else "")},
        ]
        return client.chat(
            model, msgs, format_schema=CanonicalTitle.model_json_schema(),
            keep_alive=keep_alive, temperature=temperature,
        )

    return run_with_retries(_call, "", CanonicalTitle, max_retries).canonical_title


def decide_concept(
    client: OllamaClient, model: str, canonical_title: str, summary: str,
    candidates: list[ConceptMatch], vault_names: set[str], known_concepts: set[str],
    *, max_retries: int, temperature: float, keep_alive: str | int, max_prerequisites: int,
) -> ResolutionOutput:
    """LLM decision (same/related/new) + ordered prereqs; schema-validated + retry."""
    cand_lines = "\n".join(
        f"- {c.canonical_title} (note: {c.source_note}, cosine={c.similarity:.3f})" for c in candidates
    ) or "- (none)"
    prompt = (
        f"Concept: {canonical_title}\n"
        f"Summary: {summary}\n\n"
        f"Existing candidate concepts (cosine >= threshold):\n{cand_lines}\n\n"
        f"Known vault notes: {', '.join(sorted(vault_names)) or '(none)'}\n"
        "Return JSON: decision, reason, target_note, prerequisites[{name, why}] (max 6, ordered)."
    )

    def _call(p: str) -> str:
        msgs = [
            {"role": "system", "content": _DECISION_SYSTEM},
            {"role": "user", "content": prompt + (f"\n\n{p}" if p else "")},
        ]
        return client.chat(
            model, msgs, format_schema=ResolutionOutput.model_json_schema(),
            keep_alive=keep_alive, temperature=temperature,
        )

    out = run_with_retries(_call, "", ResolutionOutput, max_retries)
    prereqs = order_prerequisites(out.prerequisites, max_prerequisites)
    prereqs = mark_prereqs_in_vault(prereqs, vault_names, known_concepts)
    return out.model_copy(update={"prerequisites": prereqs})


# ---------- custom sequenced stage (one GPU model at a time + batch) ----------

@dataclass
class _Prepared:
    video: Video
    understanding: ReelUnderstanding
    concepts: ConceptSet
    source_file: str


def run_resolve_stage(
    cfg: AppConfig,
    conn: sqlite3.Connection,
    logger: object,
    *,
    max_attempts: int | None = None,
    only_sha256: str | None = None,
    sleep: Callable[[float], None] = time.sleep,  # noqa: ARG001 - retry handled by pipeline-level wrapper
) -> StageResult:
    stage = Stage.RESOLVE
    result = StageResult(stage=str(stage))
    info = getattr(logger, "info", None)
    warning = getattr(logger, "warning", None)

    rcfg = cfg.resolve
    max_attempts = max_attempts if max_attempts is not None else cfg.stages.max_attempts
    resolve_model = cfg.llm.api_model if cfg.llm.backend == "api" else cfg.ollama.resolve_model
    embed_model = effective_embedding_model(cfg)
    keep_alive = cfg.ollama.keep_alive
    unload_keep_alive = cfg.ollama.unload_keep_alive
    max_retries = cfg.llm.max_retries
    temperature = cfg.llm.temperature

    order = active_order()
    requires = requires_of(stage, order)

    with stage_span(logger, stage):
        runnable = select_runnable(conn, stage, requires, max_attempts, only_sha256)
        if not runnable:
            if callable(info):
                info("nothing_to_do", stage=str(stage))
            return result

        client = (
            make_llm_client(cfg)
            if cfg.llm.backend == "api"
            else OllamaClient(base_url=cfg.ollama.base_url, timeout_seconds=cfg.ollama.request_timeout_seconds)
        )
        index = FlatNumpyIndex(rcfg.concepts_dir)
        vault_names = scan_vault_names(cfg.paths.vault)
        failed_shas: set[str] = set()

        def _fail(video: Video, exc: Exception) -> None:
            reason = f"{type(exc).__name__}: {exc}"
            try:
                mark_failed(conn, video.sha256, stage, error=reason)
            except Exception:  # noqa: BLE001
                pass
            failed_shas.add(video.sha256)
            result.failed += 1
            if callable(warning):
                warning("job_failed", stage=str(stage), sha256=video.sha256, source_file=video.path, reason=reason)

        for video in runnable:
            mark_running(conn, video.sha256, stage)

        # ---- Pass A: LLM canonical titles (loaded once; unloaded) ----
        prepared: list[_Prepared] = []
        try:
            for video in runnable:
                try:
                    up = cfg.paths.cache / video.sha256 / "understanding.json"
                    doc = UnderstandingDocument.model_validate_json(up.read_text(encoding="utf-8"))
                    u = doc.understanding
                    concepts = extract_concepts(u, rcfg.max_secondary)
                    prepared.append(
                        _Prepared(video=video, understanding=u, concepts=concepts, source_file=Path(video.path).name)
                    )
                except Exception as exc:  # noqa: BLE001
                    _fail(video, exc)

            for p in prepared:
                try:
                    primary = p.concepts.primary
                    canonical = canonicalize_title(
                        client, resolve_model, primary.name, primary.summary,
                        max_retries=max_retries, temperature=temperature, keep_alive=keep_alive,
                    )
                    p.concepts.primary.canonical_title = canonical
                except Exception as exc:  # noqa: BLE001
                    _fail(p.video, exc)
            prepared = [p for p in prepared if p.video.sha256 not in failed_shas]
        finally:
            client.unload(resolve_model, keep_alive=unload_keep_alive)
            free_gpu_memory(logger)

        # ---- Pass B: embedding model (loaded once; unloaded) ----
        embedded: dict[str, dict[str, list[float]]] = {}
        if prepared:
            try:
                for p in prepared:
                    sha = p.video.sha256
                    primary = p.concepts.primary
                    canonical = primary.canonical_title or primary.name
                    title_for_embed = canonical
                    vecs: dict[str, list[float]] = {}
                    vecs["__primary__"] = client.embed(
                        embed_model, concept_embedding_text(title_for_embed, primary.summary), keep_alive=keep_alive
                    )
                    for sec in p.concepts.secondary:
                        try:
                            vecs[sec.name] = client.embed(
                                embed_model, concept_embedding_text(sec.name, sec.summary), keep_alive=keep_alive
                            )
                        except Exception:  # noqa: BLE001 - secondary embedding best-effort
                            vecs[sec.name] = []
                    embedded[sha] = vecs
            finally:
                client.unload(embed_model, keep_alive=unload_keep_alive)
                free_gpu_memory(logger)

        # ---- Pass C: LLM decision + prerequisites (loaded once; unloaded) ----
        try:
            for p in prepared:
                sha = p.video.sha256
                if sha in failed_shas:
                    continue
                try:
                    primary = p.concepts.primary
                    canonical = primary.canonical_title or primary.name
                    vecs = embedded.get(sha, {})
                    primary_vec = vecs.get("__primary__", [])

                    # search existing concepts (excluding self/source sha)
                    raw_candidates = index.search(
                        primary_vec, k=rcfg.top_k, threshold=rcfg.cosine_threshold
                    ) if primary_vec else []
                    candidates = [c for c in raw_candidates if c.source_sha256 != sha]
                    best = candidates[0] if candidates else None

                    known = index.titles() | vault_names
                    decision = decide_concept(
                        client, resolve_model, canonical, primary.summary, candidates,
                        vault_names, known, max_retries=max_retries, temperature=temperature,
                        keep_alive=keep_alive, max_prerequisites=rcfg.max_prerequisites,
                    )

                    action = action_for_decision(decision.decision)
                    matched = (best.canonical_title if best else None) or decision.target_note
                    related_notes = [c.source_note for c in candidates if c.source_note]
                    if decision.target_note and decision.target_note not in related_notes:
                        related_notes.append(decision.target_note)
                    related_notes = [n for n in related_notes if n]

                    if action in ("merge", "link_only"):
                        target = decision.target_note or (best.source_note if best else None) or slugify(canonical)
                    else:
                        target = slugify(canonical)

                    out_path = cfg.paths.cache / sha / "resolution.json"
                    doc = ResolutionDocument(
                        sha256=sha,
                        source_file=p.source_file,
                        primary_concept=primary.name,
                        canonical_title=canonical,
                        secondary_concepts=[s.name for s in p.concepts.secondary],
                        action=action,  # type: ignore[arg-type]
                        target_note=target,
                        related_notes=sorted(set(related_notes)),
                        prerequisites=decision.prerequisites,
                        matched_existing=matched,
                        similarity=(best.similarity if best else None),
                        model=resolve_model,
                        embedding_model=embed_model,
                        created=datetime.now(timezone.utc).isoformat(),
                    )
                    write_json_atomic(out_path, doc.model_dump_json(indent=2))
                    ResolutionDocument.model_validate_json(out_path.read_text(encoding="utf-8"))

                    # persist concepts + vectors to flat numpy index
                    note_name = target or slugify(canonical)
                    if primary_vec:
                        index.add(
                            primary_vec, canonical_title=canonical, source_note=note_name,
                            source_sha256=sha, concept="primary",
                        )
                    for sec in p.concepts.secondary:
                        sv = vecs.get(sec.name, [])
                        if sv and index.dims == len(sv):
                            index.add(
                                sv, canonical_title=sec.name, source_note=note_name,
                                source_sha256=sha, concept="secondary",
                            )

                    mark_succeeded(conn, sha, stage)
                    result.processed += 1
                    if callable(info):
                        info("job_succeeded", stage=str(stage), sha256=sha, source_file=p.source_file, action=action)
                except Exception as exc:  # noqa: BLE001
                    _fail(p.video, exc)
        finally:
            client.unload(resolve_model, keep_alive=unload_keep_alive)
            free_gpu_memory(logger)

        index.save()

    return result


@dataclass
class ResolveProcessor:
    """Stage `resolve`. Registered for gating; executed via run_resolve_stage."""

    stage: Stage = Stage.RESOLVE
    requires: tuple[Stage, ...] | None = (Stage.UNDERSTAND,)

    def setup(self, ctx: StageContext) -> None:
        return None

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:  # pragma: no cover - custom runner
        raise RuntimeError("resolve uses run_resolve_stage, not per-video process")

    def teardown(self, ctx: StageContext) -> None:
        return None


register_processor(ResolveProcessor())
