from __future__ import annotations

import pytest

from reel2notes.stages.frames import (
    ahash_gray16x16,
    candidate_times,
    cap_indices,
    hamming_distance,
    parse_duration_seconds,
    parse_scene_timestamps,
    scale_filter,
    select_kept_indices,
)

# ---------- scene parsing ----------

def test_parse_scene_timestamps() -> None:
    stderr = (
        "frame pts_time:0.500 scene:0.9\n"
        "frame pts_time:1.250 scene:0.8\n"
        "frame pts_time:0.500 scene:0.7\n"  # dup
        "frame pts_time:3.000 scene:0.95\n"
        "noise\n"
    )
    assert parse_scene_timestamps(stderr) == [0.5, 1.25, 3.0]


def test_parse_scene_timestamps_none() -> None:
    assert parse_scene_timestamps("") == []
    assert parse_scene_timestamps("nothing here") == []


def test_parse_duration_seconds() -> None:
    assert parse_duration_seconds("12.5\n") == 12.5
    assert parse_duration_seconds("0") is None
    assert parse_duration_seconds("N/A") is None
    assert parse_duration_seconds("") is None
    assert parse_duration_seconds("garbage") is None


# ---------- candidate timestamps ----------

def test_candidate_times_always_first_last() -> None:
    times = candidate_times(10.0, [2.0, 5.0, 8.0])
    assert times[0] == 0.0
    assert times[-1] == pytest.approx(9.95)  # last frame ~ duration - epsilon
    assert 2.0 in times and 5.0 in times and 8.0 in times


def test_candidate_times_unknown_duration() -> None:
    times = candidate_times(None, [1.0])
    assert times[0] == 0.0 and 1.0 in times and len(times) == 2


def test_candidate_times_clamps_and_dedups() -> None:
    times = candidate_times(5.0, [-1.0, 0.0, 0.01, 4.999, 5.0, 99.0])
    assert times[0] == 0.0
    assert all(t <= 5.0 for t in times)
    assert len(times) == len(set(times))
    assert times == sorted(times)


def test_candidate_times_empty_scene() -> None:
    assert candidate_times(3.0, []) == [0.0, pytest.approx(2.95)]


# ---------- perceptual hash ----------

def test_ahash_uniform_and_structure() -> None:
    assert ahash_gray16x16([0] * 256) == ahash_gray16x16([255] * 256)  # documented aHash edge
    half = [0] * 128 + [255] * 128
    h = ahash_gray16x16(half)
    assert bin(h).count("1") == 128
    # high bit region set
    assert h != 0


def test_ahash_requires_256() -> None:
    with pytest.raises(ValueError):
        ahash_gray16x16([0] * 10)


def test_hamming_distance() -> None:
    assert hamming_distance(0, 0) == 0
    assert hamming_distance(0b1010, 0b0101) == 4
    assert hamming_distance(1, 1) == 0
    assert hamming_distance(0, 2**64 - 1) == 64


def test_scale_filter() -> None:
    s = scale_filter(1024)
    assert "1024" in s and "min(1024" in s and "-2" in s


# ---------- selection: dedup + cap + first/last ----------

def test_select_kept_indices_drops_near_duplicates() -> None:
    # 4 frames; frames 1 & 2 nearly identical phash; keep first occurrence
    timestamps = [0.0, 1.0, 2.0, 3.0]
    phashes = [0, 255, 255, 2**64 - 1]  # hamming(255,255)=0 dup; hamming(255,0)=8>5
    kept = select_kept_indices(timestamps, phashes, phash_threshold=5, cap=12)
    assert kept[0] == 0 and kept[-1] == 3  # first + last
    assert len(kept) == 3  # one of the near-dup pair dropped


def test_select_kept_indices_always_first_last() -> None:
    timestamps = [0.0, 1.0, 2.0]
    phashes = [7, 7, 7]  # all identical
    kept = select_kept_indices(timestamps, phashes, phash_threshold=5, cap=12)
    assert kept == [0, 2]  # first + last rescued


def test_select_kept_indices_cap_keeps_first_last() -> None:
    n = 30
    timestamps = [float(i) for i in range(n)]
    phashes = [i * 1_000_000 for i in range(n)]  # all distinct
    kept = select_kept_indices(timestamps, phashes, phash_threshold=0, cap=12)
    assert len(kept) == 12
    assert kept[0] == 0 and kept[-1] == n - 1
    assert kept == sorted(kept)


def test_select_kept_indices_empty() -> None:
    assert select_kept_indices([], [], 5, 12) == []


def test_cap_indices() -> None:
    assert cap_indices(0, 12) == []
    assert cap_indices(5, 12) == [0, 1, 2, 3, 4]
    assert cap_indices(5, 1) == [0]
    k = cap_indices(100, 12)
    assert len(k) == 12 and k[0] == 0 and k[-1] == 99
    assert k == sorted(k)
    assert cap_indices(10, 0) == []
