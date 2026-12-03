from __future__ import annotations

import html
from pathlib import Path

from reel2notes.models.artifacts import FramesDocument, OcrDocument


def render_contact_sheet_html(
    title: str,
    frames_doc: FramesDocument | None,
    ocr_doc: OcrDocument | None,
    frames_dir_rel: str = "frames",
) -> str:
    """HTML contact sheet: frame thumbnail next to OCR text. Pure logic."""
    frames = frames_doc.frames if frames_doc else []
    ocr_by_index: dict[int, list[str]] = {}
    if ocr_doc:
        for f in ocr_doc.frames:
            ocr_by_index[f.frame_index] = [b.text for b in f.blocks]

    rows: list[str] = []
    for frame in frames:
        text = "\n".join(ocr_by_index.get(frame.index, []))
        img_src = html.escape(f"{frames_dir_rel}/{frame.file}")
        rows.append(
            f"""
      <div class="row">
        <div class="frame">
          <img src="{img_src}" alt="frame {frame.index}" loading="lazy">
          <div class="meta">#{frame.index} &middot; {frame.timestamp_seconds:.2f}s &middot; phash {frame.phash}</div>
        </div>
        <div class="ocr"><pre>{html.escape(text) if text else '<em>(no OCR text)</em>'}</pre></div>
      </div>"""
        )

    body = "\n".join(rows) if rows else '<p class="empty">No frames.</p>'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 1.5rem; background: #fafafa; color: #111; }}
  h1 {{ font-size: 1.2rem; }}
  .row {{ display: flex; gap: 1rem; padding: .75rem; border: 1px solid #ddd; border-radius: 8px;
          background: #fff; margin-bottom: .75rem; align-items: flex-start; }}
  .frame img {{ max-width: 320px; max-height: 320px; border: 1px solid #ccc; }}
  .meta {{ font-size: .75rem; color: #666; margin-top: .25rem; }}
  .ocr pre {{ margin: 0; white-space: pre-wrap; font-family: ui-monospace, Consolas, monospace;
              font-size: .82rem; line-height: 1.35; }}
  .empty {{ color: #666; }}
  em {{ color: #999; }}
</style>
</head>
<body>
<h1>{html.escape(title)}</h1>
<p>Frames: {len(frames)} &middot; engine: {html.escape(ocr_doc.engine) if ocr_doc else 'n/a'}</p>
{body}
</body>
</html>
"""


def write_contact_sheet(sha256: str, cache_dir: Path, output: Path) -> Path:
    """Write contact sheet HTML for one cached reel. Returns output path."""
    frames_json = cache_dir / "frames" / "frames.json"
    ocr_json = cache_dir / "ocr.json"
    frames_doc = (
        FramesDocument.model_validate_json(frames_json.read_text(encoding="utf-8"))
        if frames_json.exists()
        else None
    )
    ocr_doc = (
        OcrDocument.model_validate_json(ocr_json.read_text(encoding="utf-8"))
        if ocr_json.exists()
        else None
    )
    # images referenced relative to the output HTML location
    frames_dir_rel = _relative(cache_dir / "frames", output.parent)
    html_text = render_contact_sheet_html(f"contact sheet {sha256}", frames_doc, ocr_doc, frames_dir_rel)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html_text, encoding="utf-8")
    return output


def _relative(target: Path, start: Path) -> str:
    try:
        return target.resolve().relative_to(start.resolve()).as_posix()
    except ValueError:
        import os

        return os.path.relpath(target, start).replace("\\", "/")
