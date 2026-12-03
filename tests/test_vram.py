from __future__ import annotations

from reel2notes.stages.common import parse_vram_mib


def test_parse_single_gpu() -> None:
    assert parse_vram_mib("1234\n") == 1234
    assert parse_vram_mib("  512  \n") == 512


def test_parse_multiple_gpus_summed() -> None:
    assert parse_vram_mib("100\n200\n300\n") == 600


def test_parse_fractional_values() -> None:
    assert parse_vram_mib("1234.5\n") == 1234


def test_parse_empty_or_garbage() -> None:
    assert parse_vram_mib("") is None
    assert parse_vram_mib("\n  \n") is None
    assert parse_vram_mib("N/A\n") is None
    assert parse_vram_mib("[Not Supported]\n") is None


def test_parse_mixed_lines_skips_garbage() -> None:
    assert parse_vram_mib("N/A\n100\n") == 100
