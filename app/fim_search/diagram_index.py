"""Build the SSM/WDM figure index (figure number -> file/page/title) from PDF bookmarks.

Bookmark entries at figure level look like "21-25-11, Page 101, CABIN AIR RECIRCULATION SYSTEM".
The first Page entry of each figure is the jump target.
"""
import json
import re
import time
from pathlib import Path

import pymupdf

FIG_RE = re.compile(r"^(\d{2}-\d{2}-\d{2}), Page \d+, (.*)$")


def build_diagram_index(manual_dir, out_dir) -> dict:
    manual_dir, out_dir = Path(manual_dir), Path(out_dir)
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    figures = {}
    for pdf in sorted(manual_dir.glob("*.PDF")):
        doc = pymupdf.open(pdf)
        for lvl, title, page in doc.get_toc():
            m = FIG_RE.match(title.strip())
            if m and m.group(1) not in figures:  # first page of the figure wins
                figures[m.group(1)] = {"title": m.group(2).strip(), "file": pdf.name, "page": page}
        doc.close()
    out = [{"figure": f, **v} for f, v in sorted(figures.items())]
    (out_dir / "diagram_index.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return {"figures": len(out), "parse_seconds": round(time.time() - t0)}


def load_index(data_dir) -> dict:
    """figure number -> {title, file, page}; empty dict when the index is missing."""
    path = Path(data_dir) / "diagram_index.json"
    if not path.exists():
        return {}
    return {e["figure"]: {k: e[k] for k in ("title", "file", "page")}
            for e in json.loads(path.read_text(encoding="utf-8"))}
