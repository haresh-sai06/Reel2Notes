from __future__ import annotations

import hashlib
from pathlib import Path

from reel2notes.stages.prompt_version import PROMPT_TEMPLATES, prompt_version, prompt_versions


def test_prompt_version_is_sha256_of_file_content() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "reel2notes" / "templates"
    name = "beginner.prompt.j2"
    expected = hashlib.sha256((root / name).read_bytes()).hexdigest()
    assert prompt_version(name, root) == expected


def test_prompt_versions_all_files() -> None:
    pv = prompt_versions()
    assert set(pv) == set(PROMPT_TEMPLATES) == {"beginner.prompt.j2", "intermediate.prompt.j2", "deep.prompt.j2"}
    assert all(len(h) == 64 for h in pv.values())
