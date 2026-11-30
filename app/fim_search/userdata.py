"""User-maintained data kept outside fim.db so that rebuilding the database never loses it."""
import csv
import threading
from datetime import datetime
from pathlib import Path

from .config import USER_DATA_DIR
from .glossary import USER_GLOSSARY

TITLES_PATH = USER_DATA_DIR / "task_titles_zh.csv"  # ref,title_zh (proofread Chinese titles)
FEEDBACK_PATH = USER_DATA_DIR / "feedback.csv"  # query,expected,time: same format as tests/eval_*.csv
CATEGORIES = ("component", "system", "indication", "state", "location", "generic", "phase", "ignore")
_lock = threading.Lock()


def _append(path: Path, header: list[str], row: list[str]) -> None:
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(header)
        writer.writerow(row)


def load_titles() -> dict[str, str]:
    if not TITLES_PATH.exists():
        return {}
    with TITLES_PATH.open(encoding="utf-8-sig", newline="") as f:
        return {r["ref"]: r["title_zh"] for r in csv.DictReader(f) if r.get("title_zh")}


def save_title(ref: str, title_zh: str) -> dict[str, str]:
    with _lock:
        titles = load_titles()
        if title_zh.strip():
            titles[ref] = title_zh.strip()
        else:
            titles.pop(ref, None)
        with TITLES_PATH.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["ref", "title_zh"])
            writer.writerows(sorted(titles.items()))
        commit_changes(f"校对标题 {ref}")
        return titles


def add_glossary_term(zh: str, en: str, category: str) -> None:
    zh, en = zh.strip(), en.strip().lower()
    if not zh or not en or "," in zh + en or category not in CATEGORIES:
        raise ValueError("zh/en 不能为空且不能含逗号，category 必须是：" + "/".join(CATEGORIES))
    with _lock:
        _append(USER_GLOSSARY, ["zh", "en", "category"], [zh, en, category])
    commit_changes(f"补充词条 {zh}")


def add_feedback(query: str, ref: str) -> None:
    with _lock:
        _append(FEEDBACK_PATH, ["query", "expected", "time"],
                [query.strip(), ref, datetime.now().isoformat(timespec="seconds")])
    commit_changes(f"正确答案 {ref}")


def commit_changes(message: str) -> None:
    """Snapshot the user-data folder into its git repository. Best effort: failures are silent."""
    import subprocess
    try:
        if TITLES_PATH.parent != USER_DATA_DIR or not (USER_DATA_DIR / ".git").exists():
            return  # tests rebind the paths elsewhere; only the real folder is versioned
        def git(*args):
            subprocess.run(["git", "-C", str(USER_DATA_DIR), "-c", "user.name=排故检索系统",
                            "-c", "user.email=local@fim-search", *args],
                           capture_output=True, timeout=10)
        git("add", "-A")
        if subprocess.run(["git", "-C", str(USER_DATA_DIR), "diff", "--cached", "--quiet"],
                          capture_output=True, timeout=10).returncode != 0:
            git("commit", "-m", message)
    except Exception:
        pass


def load_feedback() -> list[tuple[str, str]]:
    """(query, ref) pairs the user confirmed, oldest first; duplicates keep the latest."""
    if not FEEDBACK_PATH.exists():
        return []
    with FEEDBACK_PATH.open(encoding="utf-8-sig", newline="") as f:
        rows = [(r["query"].strip(), r["expected"].strip()) for r in csv.DictReader(f)
                if r.get("query") and r.get("expected")]
    latest = {}
    for query, ref in rows:
        latest[query] = ref
    return sorted(latest.items())


def remove_feedback(query: str) -> int:
    """Delete every feedback row for this query. Returns the number removed."""
    if not FEEDBACK_PATH.exists():
        return 0
    with FEEDBACK_PATH.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    header, data = rows[0], rows[1:]
    kept = [r for r in data if not r or r[0].strip() != query.strip()]
    removed = len(data) - len(kept)
    if removed:
        with _lock:
            with FEEDBACK_PATH.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(header)
                writer.writerows(kept)
        commit_changes(f"删除反馈 {query[:30]}")
    return removed
