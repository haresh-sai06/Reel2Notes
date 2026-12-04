from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from reel2notes.models.writing import BeginnerNote, DeepNote

# ---------- pure logic ----------

@dataclass
class AnkiCard:
    front: str
    back: str
    kind: str  # self_check | interview | cloze
    cloze_text: str | None = None


def make_cloze(text: str, term: str, number: int = 1) -> str | None:
    """Turn `term` occurrences in `text` into `{{cN::term}}`. Pure. None if absent."""
    if not term or not text:
        return None
    pattern = re.compile(re.escape(term), re.IGNORECASE)
    if not pattern.search(text):
        return None
    return pattern.sub(lambda m: f"{{{{c{number}::{m.group(0)}}}}}", text, count=1)


def key_definitions(beginner: BeginnerNote) -> list[str]:
    """Key definition paragraphs. Pure."""
    return [p.text for p in beginner.definition if p.text.strip()]


def extract_anki_cards(
    title: str, beginner: BeginnerNote, deep: DeepNote
) -> list[AnkiCard]:
    """Cards from self-check questions + interview questions + cloze key definitions. Pure."""
    cards: list[AnkiCard] = []

    # self-check questions (no separate answer; verify against the note)
    for q in beginner.self_check_questions:
        cards.append(AnkiCard(front=q, back="(answer from your note; self-check)", kind="self_check"))

    # interview-style questions with answer outlines
    for iq in deep.interview_questions:
        cards.append(AnkiCard(front=iq.question, back=iq.answer_outline, kind="interview"))

    # cloze cards from key definitions (cloze out the concept term)
    for definition in key_definitions(beginner):
        cloze = make_cloze(definition, title)
        if cloze is not None:
            cards.append(AnkiCard(front="", back=definition, kind="cloze", cloze_text=cloze))
        else:
            # definition doesn't name the term; cloze out first clause as a key phrase
            cloze2 = make_cloze(definition, definition.split(".")[0].strip(), number=1)
            cards.append(AnkiCard(front="", back=definition, kind="cloze", cloze_text=cloze2 or definition))

    return cards


def stable_id(name: str) -> int:
    """Stable int id for genanki (model/deck). Pure."""
    return int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:12], 16)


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


def _sha_from_sources(fm: dict) -> str | None:
    for s in fm.get("sources") or []:
        m = re.search(r"sources/([0-9a-f]{64})", str(s))
        if m:
            return m.group(1)
    return None


def _load_level(cache_dir: Path, level: str) -> object | None:
    p = cache_dir / "write" / f"{level}.json"
    if not p.exists():
        return None
    try:
        import json

        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


# ---------- genanki export (optional dependency, lazily imported) ----------

def export_anki(vault: Path, cache: Path, output_path: Path) -> Path:
    """Build one Anki deck per concept -> single .apkg. Requires `genanki`."""
    try:
        import genanki  # optional dependency
    except ImportError as exc:  # noqa: BLE001
        raise RuntimeError("export-anki requires the `genanki` package; pip install genanki") from exc

    concepts_dir = Path(vault) / "concepts"
    concepts = sorted(concepts_dir.glob("*.md")) if concepts_dir.exists() else []

    basic_model = genanki.Model(
        stable_id("reel2notes-basic"),
        "reel2notes Basic",
        fields=[{"name": "Front"}, {"name": "Back"}],
        templates=[{
            "name": "Card 1",
            "qfmt": "{{Front}}",
            "afmt": "{{FrontSide}}<hr id=answer>{{Back}}",
        }],
    )
    cloze_model = genanki.Model(
        stable_id("reel2notes-cloze"),
        "reel2notes Cloze",
        model_type=genanki.Model.CLOZE,
        fields=[{"name": "Text"}, {"name": "Back Extra"}],
        templates=[{"name": "Cloze", "qfmt": "{{cloze:Text}}", "afmt": "{{cloze:Text}}<br>{{Back Extra}}"}],
    )

    decks: list[object] = []

    for concept_path in concepts:
        fm = _read_fm(concept_path)
        title = str(fm.get("title", concept_path.stem))
        sha = _sha_from_sources(fm)
        beginner_raw = _load_level(cache / sha, "beginner") if sha else None
        deep_raw = _load_level(cache / sha, "deep") if sha else None
        if beginner_raw is None or deep_raw is None:
            continue
        beginner = BeginnerNote.model_validate(beginner_raw)
        deep = DeepNote.model_validate(deep_raw)

        deck = genanki.Deck(stable_id(f"reel2notes::{title}"), f"reel2notes::{title}")
        for card in extract_anki_cards(title, beginner, deep):
            if card.kind == "cloze":
                deck.add_note(genanki.Note(model=cloze_model, fields=[card.cloze_text or card.back, card.back]))
            else:
                deck.add_note(genanki.Note(model=basic_model, fields=[card.front, card.back]))
        decks.append(deck)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    package = genanki.Package(decks if decks else [genanki.Deck(stable_id("reel2notes::empty"), "reel2notes::empty")])
    package.write_to_file(str(output_path))
    return output_path
