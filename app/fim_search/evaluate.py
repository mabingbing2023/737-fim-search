"""Retrieval evaluation: uv run python -m fim_search.evaluate [tests/eval_queries.csv]."""
import csv
import sys
from pathlib import Path

from .config import APP_DIR
from .search import Searcher

DEFAULT_SET = APP_DIR / "tests" / "eval_queries.csv"
CUTOFFS = (1, 3, 10)


def evaluate(path: Path, verbose: bool = True, searcher: Searcher | None = None) -> dict[int, float]:
    searcher = searcher or Searcher()
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    found = {k: 0 for k in CUTOFFS}
    for row in rows:
        expected = {e.strip() for e in row["expected"].split("|")}
        result = searcher.search(row["query"], limit=max(CUTOFFS))
        refs = [h.ref for h in result.hits]
        rank = next((i + 1 for i, r in enumerate(refs) if r in expected), None)
        for k in CUTOFFS:
            found[k] += bool(rank and rank <= k)
        if verbose and rank != 1:
            top = f"{result.hits[0].ref} {result.hits[0].title[:50]}" if result.hits else "-"
            print(f"[{'第' + str(rank) + '名' if rank else '未命中'}] {row['query']} -> 期望 {row['expected']}；第1名 {top}"
                  + (f"；未收录 {'、'.join(result.unknown)}" if result.unknown else ""))
    scores = {k: found[k] / len(rows) for k in CUTOFFS}
    print(f"\n共 {len(rows)} 条：" + "  ".join(f"Top{k} {scores[k]:.0%}" for k in CUTOFFS))
    return scores


if __name__ == "__main__":
    shared = Searcher()
    for arg in sys.argv[1:] or [str(DEFAULT_SET)]:
        print(f"== {arg}")
        evaluate(Path(arg), searcher=shared)
