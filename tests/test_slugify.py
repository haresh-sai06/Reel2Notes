from __future__ import annotations

from reel2notes.stages.write import choose_slug, slugify

SHA = "f" * 64


def test_basic() -> None:
    assert slugify("Hello World!") == "hello-world"
    assert slugify("  spaced   out  ") == "spaced-out"


def test_unicode_folded_to_ascii() -> None:
    assert slugify("Café au lait") == "cafe-au-lait"
    assert slugify("naïve résumé") == "naive-resume"


def test_punctuation_collapsed() -> None:
    assert slugify("a/b\\c:d*e?f\"g<h>i|j") == "a-b-c-d-e-f-g-h-i-j"
    assert slugify("a---b") == "a-b"
    assert slugify("--a--") == "a"


def test_empty_falls_back() -> None:
    assert slugify("") == "untitled"
    assert slugify("???") == "untitled"
    assert slugify("###") == "untitled"


def test_max_length_trimmed() -> None:
    s = slugify("x" * 200, max_length=80)
    assert len(s) == 80
    assert not s.endswith("-")


def test_choose_slug_collision_appends_sha8() -> None:
    assert choose_slug("My Reel", SHA, taken=set()) == "my-reel"
    assert choose_slug("My Reel", SHA, taken={"my-reel"}) == f"my-reel-{SHA[:8]}"
    # source stem, not LLM title
    assert choose_slug("IMG_1234", SHA, taken=set()) == "img-1234"
