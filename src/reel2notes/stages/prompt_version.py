from __future__ import annotations

import hashlib
from pathlib import Path

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"

PROMPT_TEMPLATES = (
    "beginner.prompt.j2",
    "intermediate.prompt.j2",
    "deep.prompt.j2",
)


def prompt_version(template_name: str, templates_dir: Path | None = None) -> str:
    """SHA-256 hex of a prompt FILE's content. Pure (reads file)."""
    base = templates_dir or TEMPLATES_DIR
    return hashlib.sha256((base / template_name).read_bytes()).hexdigest()


def prompt_versions(templates_dir: Path | None = None) -> dict[str, str]:
    """{prompt_file: sha256} for all known prompt files. Pure."""
    return {name: prompt_version(name, templates_dir) for name in PROMPT_TEMPLATES}
