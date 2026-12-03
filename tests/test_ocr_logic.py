from __future__ import annotations

from reel2notes.models.artifacts import FrameOcr, OcrBlock
from reel2notes.stages.ocr import (
    filter_by_confidence,
    likely_code,
    merge_repeated_text,
    normalize_block_key,
    parse_paddle_result,
    parse_rapidocr_result,
    sort_blocks,
    symbol_ratio,
)


def test_symbol_ratio() -> None:
    assert symbol_ratio("") == 0.0
    assert symbol_ratio("hello world") < 0.1
    assert symbol_ratio("{[]();=>}") > 0.8


def test_likely_code_positive() -> None:
    assert likely_code("def foo(x):\n    return x + 1")
    assert likely_code("const x = { a: 1, b: [2,3] };")
    assert likely_code("if (a && b) { do_thing(); }")
    assert likely_code("git commit -m 'msg' && git push")
    assert likely_code("for i in range(10):\n    print(i)")


def test_likely_code_negative() -> None:
    assert not likely_code("")
    assert not likely_code("   ")
    assert not likely_code("this is a normal sentence about nothing in particular.")
    assert not likely_code("hello world")


def test_filter_by_confidence_threshold() -> None:
    blocks = [
        OcrBlock(text="a", confidence=0.49),
        OcrBlock(text="b", confidence=0.5),  # kept: >= min
        OcrBlock(text="c", confidence=0.99),
    ]
    kept = filter_by_confidence(blocks, 0.5)
    assert [b.text for b in kept] == ["b", "c"]
    assert filter_by_confidence(blocks, 0.6) == [blocks[2]]


def test_normalize_block_key() -> None:
    assert normalize_block_key("  Hello   World \n") == "hello world"
    assert normalize_block_key("A") == normalize_block_key(" a ")


def test_merge_repeated_text_across_frames_preserves_layout() -> None:
    frames = [
        FrameOcr(frame_index=0, frame_file="f0.jpg", timestamp_seconds=0.0,
                 blocks=[OcrBlock(text="def foo():\n    return 1", confidence=0.9)]),
        FrameOcr(frame_index=1, frame_file="f1.jpg", timestamp_seconds=1.0,
                 blocks=[OcrBlock(text="def foo():   return 1", confidence=0.9),  # same key
                         OcrBlock(text="  indented block\n      nested", confidence=0.9)]),
        FrameOcr(frame_index=2, frame_file="f2.jpg", timestamp_seconds=2.0,
                 blocks=[OcrBlock(text="def foo():\n    return 1", confidence=0.9)]),  # repeat
    ]
    merged = merge_repeated_text(frames)
    # first occurrence kept with line breaks + indentation; repeats removed
    assert "def foo():\n    return 1" in merged
    assert merged.count("def foo") == 1  # whitespace-folded key dedups variants
    assert "  indented block\n      nested" in merged  # leading indentation preserved


def test_parse_paddle_v2() -> None:
    raw = [
        [
            [[[0, 0], [10, 0], [10, 10], [0, 10]], ("hello", 0.98)],
            [[[0, 20], [10, 20], [10, 30], [0, 30]], ("world", 0.5)],
        ]
    ]
    blocks = parse_paddle_result(raw)
    assert [b.text for b in blocks] == ["hello", "world"]
    assert blocks[0].confidence == 0.98
    assert blocks[0].bbox[0] == [0.0, 0.0]


def test_parse_paddle_none_and_empty() -> None:
    assert parse_paddle_result(None) == []
    assert parse_paddle_result([None]) == []
    assert parse_paddle_result([[]]) == []


def test_parse_paddle_v3_result_object() -> None:
    class R:
        rec_texts = ["line one", "line two"]
        rec_scores = [0.9, 0.6]
        rec_polys = [None, None]

    blocks = parse_paddle_result([R()])
    assert [b.text for b in blocks] == ["line one", "line two"]
    assert blocks[1].confidence == 0.6


def test_parse_rapidocr() -> None:
    raw = (
        [
            [[[0, 0], [5, 0], [5, 5], [0, 5]], "code;", 0.87],
            [[[0, 9], [5, 9], [5, 14], [0, 14]], "x=1", 0.6],
        ],
        0.01,
    )
    blocks = parse_rapidocr_result(raw)
    assert [b.text for b in blocks] == ["code;", "x=1"]
    assert blocks[0].confidence == 0.87


def test_sort_blocks_reading_order() -> None:
    blocks = [
        OcrBlock(text="right", confidence=1.0, bbox=[[100, 0], [110, 0], [110, 10], [100, 10]]),
        OcrBlock(text="left", confidence=1.0, bbox=[[0, 0], [10, 0], [10, 10], [0, 10]]),
        OcrBlock(text="lower", confidence=1.0, bbox=[[0, 50], [10, 50], [10, 60], [0, 60]]),
    ]
    assert [b.text for b in sort_blocks(blocks)] == ["left", "right", "lower"]
