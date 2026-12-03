from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from reel2notes.stages.concept_index import FlatNumpyIndex, cosine_similarity


def test_cosine_similarity_pure() -> None:
    assert cosine_similarity([1, 0], [1, 0]) == 1.0
    assert abs(cosine_similarity([1, 0], [0, 1])) < 1e-9
    assert abs(cosine_similarity([1, 0], [-1, 0]) + 1.0) < 1e-9
    assert abs(cosine_similarity([1, 1], [1, 1]) - 1.0) < 1e-9  # scale invariant
    assert cosine_similarity([0, 0], [1, 1]) == 0.0  # zero-norm
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([1, 2], [1]) == 0.0  # dim mismatch


def test_flat_numpy_index_add_search_threshold(tmp_path: Path) -> None:
    idx = FlatNumpyIndex(tmp_path / "concepts")
    idx.add([1.0, 0.0], canonical_title="KV cache", source_note="kv-cache", source_sha256="a")
    idx.add([0.5, 0.5], canonical_title="kv cache reuse", source_note="kv2", source_sha256="b")
    idx.add([0.0, 1.0], canonical_title="CAP theorem", source_note="cap", source_sha256="c")
    assert len(idx) == 3 and idx.dims == 2

    # query near KV cache; high threshold -> only very similar
    hits = idx.search([1.0, 0.0], k=5, threshold=0.99)
    assert [h.canonical_title for h in hits] == ["KV cache"]
    # lower threshold -> includes related kv entry, not CAP
    hits = idx.search([1.0, 0.0], k=5, threshold=0.5)
    titles = [h.canonical_title for h in hits]
    assert "KV cache" in titles and "kv cache reuse" in titles and "CAP theorem" not in titles
    # best first
    assert hits[0].similarity >= hits[-1].similarity
    # k limit
    assert len(idx.search([1.0, 0.0], k=1, threshold=0.0)) == 1


def test_flat_numpy_index_empty(tmp_path: Path) -> None:
    idx = FlatNumpyIndex(tmp_path / "none")
    assert idx.search([1.0, 0.0], k=5, threshold=0.0) == []
    assert len(idx) == 0


def test_flat_numpy_index_persist_roundtrip(tmp_path: Path) -> None:
    d = tmp_path / "concepts"
    idx = FlatNumpyIndex(d)
    idx.add([1.0, 0.0, 0.0], canonical_title="X", source_note="x", source_sha256="s")
    idx.save()
    assert (d / "index.npy").exists() and (d / "meta.json").exists()
    # npy is a real numpy matrix
    arr = np.load(d / "index.npy")
    assert arr.shape == (1, 3)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert meta[0]["canonical_title"] == "X"

    reloaded = FlatNumpyIndex(d)
    assert len(reloaded) == 1
    assert reloaded.search([1.0, 0.0, 0.0], k=1, threshold=0.99)[0].canonical_title == "X"
    assert "x" in reloaded.source_notes()
    assert "x" in reloaded.titles()


def test_flat_numpy_index_dimension_mismatch(tmp_path: Path) -> None:
    idx = FlatNumpyIndex(tmp_path / "c")
    idx.add([1.0, 0.0], canonical_title="A", source_note="a", source_sha256="s")
    try:
        idx.add([1.0, 0.0, 0.0], canonical_title="B", source_note="b", source_sha256="s")
        raised = False
    except ValueError:
        raised = True
    assert raised
    # query with wrong dim -> no matches
    assert idx.search([1.0, 0.0, 0.0], k=5, threshold=0.0) == []
