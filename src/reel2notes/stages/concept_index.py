from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


def cosine_similarity(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    """Cosine similarity in [-1, 1]; 0.0 for empty/zero-norm. Pure logic."""
    va = np.asarray(a, dtype=np.float64).ravel()
    vb = np.asarray(b, dtype=np.float64).ravel()
    if va.size == 0 or vb.size == 0 or va.size != vb.size:
        return 0.0
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na == 0.0 or nb == 0.0 or math.isnan(na) or math.isnan(nb):
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


@dataclass
class ConceptMatch:
    concept_id: int
    canonical_title: str
    source_note: str  # note name in vault
    source_sha256: str
    similarity: float


class FlatNumpyIndex:
    """Flat numpy concept index: index.npy (N x D float32) + meta.json. ~few-thousand scale."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.vec_path = self.directory / "index.npy"
        self.meta_path = self.directory / "meta.json"
        self._matrix: np.ndarray = np.zeros((0, 0), dtype=np.float32)
        self._meta: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if self.vec_path.exists():
            self._matrix = np.load(self.vec_path).astype(np.float32)
        if self.meta_path.exists():
            self._meta = json.loads(self.meta_path.read_text(encoding="utf-8"))

    def __len__(self) -> int:
        return len(self._meta)

    @property
    def dims(self) -> int:
        return int(self._matrix.shape[1]) if self._matrix.ndim == 2 and self._matrix.shape[0] else 0

    def titles(self) -> set[str]:
        return {m["canonical_title"].casefold() for m in self._meta}

    def source_notes(self) -> set[str]:
        return {m["source_note"] for m in self._meta}

    def add(self, vector: list[float], **meta: Any) -> int:
        vec = np.asarray(vector, dtype=np.float32).ravel()
        if self._matrix.size == 0:
            self._matrix = vec.reshape(1, -1)
        else:
            if vec.size != self._matrix.shape[1]:
                raise ValueError(f"dimension mismatch: index dim {self._matrix.shape[1]}, got {vec.size}")
            self._matrix = np.vstack([self._matrix, vec.reshape(1, -1)])
        concept_id = len(self._meta)
        self._meta.append({"concept_id": concept_id, **meta})
        return concept_id

    def save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        np.save(self.vec_path, self._matrix)
        self.meta_path.write_text(json.dumps(self._meta, indent=2), encoding="utf-8")

    def search(self, query: list[float], k: int = 5, threshold: float = 0.0) -> list[ConceptMatch]:
        """Top-k existing concepts with cosine >= threshold, best first. Pure-ish."""
        if len(self._meta) == 0 or self._matrix.size == 0:
            return []
        q = np.asarray(query, dtype=np.float64).ravel()
        if q.size != self._matrix.shape[1]:
            return []
        mat = self._matrix.astype(np.float64)
        qn = float(np.linalg.norm(q))
        mn = np.linalg.norm(mat, axis=1)
        denom = np.where((mn * qn) == 0.0, 1e-12, mn * qn)
        sims = (mat @ q) / denom
        order = np.argsort(-sims)
        out: list[ConceptMatch] = []
        for idx in order:
            score = float(sims[int(idx)])
            if score < threshold:
                break
            m = self._meta[int(idx)]
            out.append(
                ConceptMatch(
                    concept_id=int(m["concept_id"]),
                    canonical_title=m["canonical_title"],
                    source_note=m["source_note"],
                    source_sha256=m.get("source_sha256", ""),
                    similarity=score,
                )
            )
            if len(out) >= k:
                break
        return out
