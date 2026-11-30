"""Embed task passages: uv run python -m fim_search.build_vectors [model name]."""
import re
import sqlite3
import time

import numpy as np

from .embedder import DEFAULT_MODEL, MODELS, Embedder

DESCRIPTION_CHARS = 400


def clean_title(title: str) -> str:
    return re.sub(r"\s*-\s*Fault Isolation( Procedure)?$", "", title)


def task_passages(db: sqlite3.Connection) -> list[tuple[int, str, str]]:
    """(task_id, kind, text) for every passage worth embedding."""
    out = []
    for task_id, title, desc in db.execute("SELECT id, title, description FROM tasks ORDER BY id"):
        out.append((task_id, "title", clean_title(title)))
        desc = re.sub(r"\(\w\)\s*", "", " ".join((desc or "").split()))
        if len(desc) > 40:
            out.append((task_id, "description", desc[:DESCRIPTION_CHARS]))
    seen = set()
    for task_id, kind, lru, text in db.execute(
            "SELECT task_id, kind, lru, description FROM index_entries WHERE task_id IS NOT NULL"):
        text = f"{lru} {text}".strip() if kind == "maint_msg" else text
        if (task_id, text.lower()) not in seen:
            seen.add((task_id, text.lower()))
            out.append((task_id, kind, text))
    return out


def build(db_path, out_path, progress=None, model: str = DEFAULT_MODEL) -> None:
    """Embed every passage of the tasks in db_path into out_path. progress(done, total) is optional."""
    t0 = time.time()
    spec = MODELS[model]
    db = sqlite3.connect(db_path)
    passages = task_passages(db)
    vectors = Embedder(spec).embed_passages([p[2] for p in passages], progress=progress)
    refs = dict(db.execute("SELECT id, ref FROM tasks"))
    # Store task refs (stable across database rebuilds) rather than row ids.
    np.savez_compressed(out_path, vectors=vectors,
                        task_refs=np.array([refs[p[0]] for p in passages]),
                        kinds=np.array([p[1] for p in passages]))
    print(f"{len(passages)} passages embedded in {time.time() - t0:.0f}s -> {out_path}")


def main() -> None:
    """Rebuild the vectors of the active edition."""
    from . import editions
    ed = editions.active_edition()
    if not ed:
        raise SystemExit("还没有导入任何手册")
    build(editions.db_path(ed["key"]),
          editions.data_dir(ed["key"]) / f"vectors_{DEFAULT_MODEL}.npz",
          lambda done, total: print(f"\r{done}/{total}", end="", flush=True))


if __name__ == "__main__":
    main()
