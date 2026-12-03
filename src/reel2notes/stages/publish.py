from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from reel2notes.config import AppConfig
from reel2notes.models.job import Stage, Video
from reel2notes.models.resolution import ResolutionDocument
from reel2notes.models.understanding import UnderstandingDocument
from reel2notes.models.verify import VerifyDocument
from reel2notes.stages.common import write_text_atomic
from reel2notes.stages.pipeline import ProcessOutcome, StageContext, register_processor
from reel2notes.stages.write import slugify

# ---------- pure logic ----------

def wikilink(name: str) -> str:
    """Obsidian wikilink. Pure."""
    return f"[[{name.strip()}]]"


def build_frontmatter(
    *, title: str, aliases: list[str], tags: list[str], status: str, grounding_score: float,
    sources: list[str], prerequisites: list[str], related: list[str], created: str, updated: str,
    prompt_versions: dict[str, str] | None = None,
) -> str:
    """Obsidian-compatible YAML frontmatter. Wikilinks preserved. Pure."""
    fm = {
        "title": title,
        "aliases": sorted({a for a in aliases if a and a != title}),
        "tags": sorted({t for t in tags if t}),
        "status": status,
        "grounding_score": round(float(grounding_score), 4),
        "sources": sources,
        "prerequisites": prerequisites,
        "related": related,
        "created": created,
        "updated": updated,
        "prompt_versions": prompt_versions or {},
    }
    return yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()


def extract_body_without_frontmatter(note_md: str) -> str:
    """Strip a leading YAML frontmatter block; keep body verbatim. Pure."""
    if note_md.startswith("---"):
        parts = note_md.split("---", 2)
        if len(parts) >= 3:
            return parts[2].lstrip("\n")
    return note_md


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- git ----------

def _git(vault: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(vault), "-c", "user.name=reel2notes", "-c", "user.email=reel2notes@localhost", *args],
        capture_output=True, text=True, check=False,
    )


def ensure_git_repo(vault: Path) -> None:
    if not (vault / ".git").exists():
        _git(vault, "init")
    vault.mkdir(parents=True, exist_ok=True)


def commit_note(vault: Path, relpaths: list[str], message: str) -> bool:
    """git add relpaths + commit. Returns True if a commit was created."""
    ensure_git_repo(vault)
    for rp in relpaths:
        _git(vault, "add", rp)
    res = _git(vault, "commit", "-m", message)
    return res.returncode == 0


# ---------- vault rebuild ----------

def _note_prompt_versions(note_md: str) -> dict[str, str]:
    if note_md.startswith("---"):
        parts = note_md.split("---", 2)
        if len(parts) >= 3:
            fm = yaml.safe_load(parts[1]) or {}
            if isinstance(fm, dict) and isinstance(fm.get("prompt_versions"), dict):
                return {str(k): str(v) for k, v in fm["prompt_versions"].items()}
    return {}


def _read_fm(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            return yaml.safe_load(parts[1]) or {}
    return {}


def rebuild_index_and_moc(cfg: AppConfig) -> None:
    """Auto-generate index.md + moc/<tag>.md from concepts/."""
    vault = cfg.paths.vault
    concepts_dir = vault / "concepts"
    concepts = sorted(concepts_dir.glob("*.md")) if concepts_dir.exists() else []

    entries: list[tuple[str, str, list[str], str]] = []
    by_tag: dict[str, list[tuple[str, str]]] = {}
    for c in concepts:
        fm = _read_fm(c)
        title = str(fm.get("title", c.stem))
        tags = [str(t) for t in (fm.get("tags") or [])]
        status = str(fm.get("status", ""))
        entries.append((title, c.stem, tags, status))
        for tag in tags:
            by_tag.setdefault(tag, []).append((title, c.stem))

    now = _now()
    # index.md
    lines = [
        "---", "title: Index", f"updated: {now}", "---", "", "# Index", "",
        "## Concepts", "",
    ]
    for title, stem, tags, status in entries:
        tag_str = (" " + " ".join(f"#{t}" for t in tags)) if tags else ""
        lines.append(f"- {wikilink('concepts/' + stem)} — {title}{tag_str}")
    lines += ["", "## Maps of content", ""]
    for tag in sorted(by_tag):
        lines.append(f"- {wikilink('moc/' + slugify(tag))} ({tag})")
    write_text_atomic(vault / "index.md", "\n".join(lines) + "\n")

    # moc/<tag>.md
    moc_dir = vault / "moc"
    moc_dir.mkdir(parents=True, exist_ok=True)
    for tag, items in by_tag.items():
        body = [
            "---", f"title: {tag}", f"tag: {tag}", f"updated: {now}", "---", "",
            f"# {tag}", "", "## Concepts", "",
        ]
        for title, stem in sorted(items):
            body.append(f"- {wikilink('concepts/' + stem)} — {title}")
        write_text_atomic(moc_dir / f"{slugify(tag)}.md", "\n".join(body) + "\n")


# ---------- processor ----------

@dataclass
class PublishProcessor:
    """Stage `publish`. Emits Obsidian vault layout + sources + git commits."""

    stage: Stage = Stage.PUBLISH
    requires: tuple[Stage, ...] | None = (Stage.VERIFY,)

    def setup(self, ctx: StageContext) -> None:
        ensure_git_repo(ctx.cfg.paths.vault)
        (ctx.cfg.paths.vault / "concepts").mkdir(parents=True, exist_ok=True)
        (ctx.cfg.paths.vault / "sources").mkdir(parents=True, exist_ok=True)

    def process(self, ctx: StageContext, video: Video) -> ProcessOutcome:
        cfg = ctx.cfg
        sha = video.sha256
        cache_dir = cfg.paths.cache / sha
        vault = cfg.paths.vault

        note_md = _read(cache_dir / "note.md")
        understanding = _load_understanding(cache_dir)
        resolution = _load_resolution(cache_dir)
        verify = _load_verify(cache_dir)

        transcript_text = _transcript_text(cache_dir)
        ocr_text = _ocr_text(cache_dir)

        title = (resolution.canonical_title if resolution and resolution.canonical_title
                 else (understanding.topic if understanding else slugify(video.path)))
        slug = (resolution.target_note if resolution and resolution.target_note else slugify(title))

        # aliases / tags / prerequisites / related
        aliases = [title]
        if understanding:
            aliases += [kc.name for kc in understanding.key_concepts]
        if resolution:
            aliases += [resolution.primary_concept, resolution.canonical_title]
            aliases += list(resolution.secondary_concepts)
        tags = _tags(understanding, resolution)

        prereqs = [p.name for p in (resolution.prerequisites if resolution else [])]
        prereq_links = [wikilink(p) for p in prereqs]
        related = [wikilink(n) for n in (resolution.related_notes if resolution else [])]
        related = [n for n in related if n != wikilink(title)]

        source_link = wikilink(f"sources/{sha}")
        sources = [source_link]

        needs_review = bool(verify and verify.status == "needs_review")
        status = "needs_review" if needs_review else "published"
        grounding = verify.grounding_score if verify else 1.0

        existing = _read_fm(vault / "concepts" / f"{slug}.md")
        created = str(existing.get("created") or _now())
        updated = _now()

        prompt_versions = _note_prompt_versions(note_md)
        fm = build_frontmatter(
            title=title, aliases=sorted({a for a in aliases if a}), tags=tags, status=status,
            grounding_score=grounding, sources=sources, prerequisites=prereq_links,
            related=related, created=created, updated=updated, prompt_versions=prompt_versions,
        )
        body = extract_body_without_frontmatter(note_md)
        concept_md = f"---\n{fm}\n---\n\n{body.strip()}\n"
        concept_rel = f"concepts/{slug}.md"
        write_text_atomic(vault / concept_rel, concept_md)

        # sources/<sha>.md : transcript + OCR summary + understanding (NOT the video)
        source_md = _render_source(sha, video, transcript_text, ocr_text, cache_dir / "understanding.json")
        source_rel = f"sources/{sha}.md"
        write_text_atomic(vault / source_rel, source_md)

        # one commit per published note
        commit_note(vault, [concept_rel, source_rel], f"publish({slug}): {title}")
        return ProcessOutcome(skipped=False)

    def teardown(self, ctx: StageContext) -> None:
        rebuild_index_and_moc(ctx.cfg)
        # commit generated index + MOC
        _git(ctx.cfg.paths.vault, "add", "index.md", "moc")
        _git(ctx.cfg.paths.vault, "commit", "-m", "publish: rebuild index + maps-of-content")


def _tags(understanding: object, resolution: object) -> list[str]:
    tags: list[str] = []
    u = understanding
    if u is not None:
        ct = getattr(u, "content_type", None)
        if ct:
            tags.append(str(ct))
        dg = getattr(u, "difficulty_guess", None)
        if dg:
            tags.append(str(dg))
    r = resolution
    if r is not None:
        for s in getattr(r, "secondary_concepts", []) or []:
            tags.append(slugify(str(s)))
    return sorted({t for t in tags if t})


def _render_source(sha: str, video: Video, transcript_text: str, ocr_text: str, understanding_path: Path) -> str:
    understanding = _read(understanding_path)
    now = _now()
    return (
        f"---\ntitle: Source {sha[:12]}\nsha256: {sha}\nsource_file: {Path(video.path).name}\ncreated: {now}\n---\n\n"
        f"# Source {sha[:12]}\n\n"
        f"Original file: `{Path(video.path).name}` (not copied into the vault).\n\n"
        f"## Transcript\n\n{transcript_text or '_no transcript_'}\n\n"
        f"## OCR summary\n\n{ocr_text or '_no on-screen text_'}\n\n"
        f"## Understanding\n\n```json\n{understanding.strip() or '{}'}\n```\n"
    )


def _load_understanding(cache_dir: Path) -> object | None:
    p = cache_dir / "understanding.json"
    try:
        return UnderstandingDocument.model_validate_json(p.read_text(encoding="utf-8")).understanding
    except Exception:  # noqa: BLE001
        return None


def _load_resolution(cache_dir: Path) -> ResolutionDocument | None:
    try:
        return ResolutionDocument.model_validate_json((cache_dir / "resolution.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _load_verify(cache_dir: Path) -> VerifyDocument | None:
    try:
        return VerifyDocument.model_validate_json((cache_dir / "verify.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _transcript_text(cache_dir: Path) -> str:
    from reel2notes.models.transcript import Transcript

    try:
        return Transcript.model_validate_json((cache_dir / "transcript.json").read_text(encoding="utf-8")).full_text
    except Exception:  # noqa: BLE001
        return ""


def _ocr_text(cache_dir: Path) -> str:
    from reel2notes.models.artifacts import OcrDocument

    try:
        return OcrDocument.model_validate_json((cache_dir / "ocr.json").read_text(encoding="utf-8")).merged_text
    except Exception:  # noqa: BLE001
        return ""


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


register_processor(PublishProcessor())
