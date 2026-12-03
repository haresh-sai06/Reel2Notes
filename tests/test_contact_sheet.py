from __future__ import annotations

from reel2notes.models.artifacts import FrameInfo, FrameOcr, FramesDocument, OcrBlock, OcrDocument
from reel2notes.stages.contact_sheet import render_contact_sheet_html

SHA = "a" * 64


def _frames() -> FramesDocument:
    return FramesDocument(
        sha256=SHA, video="reel.mp4", duration_seconds=3.0, scene_threshold=0.4,
        max_frames=12, phash_threshold=5, max_long_edge=1024, created="t",
        frames=[FrameInfo(index=0, timestamp_seconds=0.0, file="frame_0000.jpg", phash=1)],
    )


def _ocr() -> OcrDocument:
    return OcrDocument(
        sha256=SHA, engine="paddleocr", min_confidence=0.5, created="t",
        frames=[FrameOcr(frame_index=0, frame_file="frame_0000.jpg", timestamp_seconds=0.0,
                         blocks=[OcrBlock(text="def foo():\n    return 1", confidence=0.9, likely_code=True)])],
        merged_text="def foo():\n    return 1",
    )


def test_contact_sheet_thumbnail_and_ocr_side_by_side() -> None:
    html = render_contact_sheet_html("t", _frames(), _ocr(), "frames")
    assert "<img src=\"frames/frame_0000.jpg\"" in html
    assert "<pre>def foo():\n    return 1</pre>" in html  # line breaks + indentation preserved
    assert "0.00s" in html
    assert "class=\"row\"" in html


def test_contact_sheet_escapes_html() -> None:
    ocr = _ocr()
    ocr.frames[0].blocks[0].text = "<script>alert(1)</script>"
    html = render_contact_sheet_html("t", _frames(), ocr, "frames")
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_contact_sheet_without_ocr() -> None:
    html = render_contact_sheet_html("t", _frames(), None, "frames")
    assert "(no OCR text)" in html


def test_contact_sheet_no_frames() -> None:
    html = render_contact_sheet_html("t", None, None, "frames")
    assert "No frames." in html
