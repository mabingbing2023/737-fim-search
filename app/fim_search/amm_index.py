"""Build the AMM task index (task number -> file/page/title) from PDF bookmarks.

The AMM is only indexed for lookup, not full-text search: the FIM says which AMM task
to use, so a task-number -> page mapping is all the jump feature needs.
"""
import json
import re
import time
from pathlib import Path

import pymupdf

TASK_RE = re.compile(r"^Task (\d{2}-\d{2}-\d{2}-\d{3}-\d{3}(?:-[A-Z0-9]{3})?)\s*[-–]\s*(.*)$")


def build_amm_index(manual_dir, out_dir) -> dict:
    """Scan every PDF's table of contents for Task entries. Writes amm_tasks.json, returns stats."""
    manual_dir, out_dir = Path(manual_dir), Path(out_dir)
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    tasks = {}
    for pdf in sorted(manual_dir.glob("*.PDF")):
        doc = pymupdf.open(pdf)
        for lvl, title, page in doc.get_toc():
            m = TASK_RE.match(title.strip())
            if m and m.group(1) not in tasks:  # first occurrence wins; duplicates are effectivity variants
                tasks[m.group(1)] = {"title": m.group(2).strip(), "file": pdf.name, "page": page}
        doc.close()
    out = [{"task": t, **v} for t, v in sorted(tasks.items())]
    (out_dir / "amm_tasks.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return {"amm_tasks": len(out), "parse_seconds": round(time.time() - t0)}


def load_index(data_dir) -> dict:
    """task number -> {title, file, page}; empty dict when the index is missing."""
    path = Path(data_dir) / "amm_tasks.json"
    if not path.exists():
        return {}
    return {e["task"]: {k: e[k] for k in ("title", "file", "page")}
            for e in json.loads(path.read_text(encoding="utf-8"))}
