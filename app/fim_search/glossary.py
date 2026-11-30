"""Chinese -> English term mapping using the editable CSV glossaries in glossary/."""
import csv
import re
from dataclasses import dataclass
from pathlib import Path

from .config import APP_DIR, USER_DATA_DIR

GLOSSARY_DIR = APP_DIR / "glossary"
BASE_GLOSSARY = GLOSSARY_DIR / "base_glossary.csv"
USER_GLOSSARY = USER_DATA_DIR / "user_glossary.csv"  # user additions, override base entries
OPTIONAL_CATEGORIES = {"location", "generic", "phase"}
CJK_RE = re.compile(r"[\u3400-\u9fff]")
# Filler words in maintenance reports that carry no search meaning.
IGNORE_WORDS = [
    "的时候", "时候", "出现", "发现", "报告", "反映", "机组", "机务", "飞机", "之后", "以后", "以前",
    "期间", "情况", "现象", "一下", "怎么办", "怎么", "什么", "为什么", "如何", "排故", "检查", "处理",
    "请问", "一直是", "总是", "经常", "有时", "然后", "并且", "而且", "但是", "同时", "时",
]
STOP_CHARS = set("器号的了在后是有和与及或也就还又都把被让给对从向往一个这那吗呢吧啊呀哦嗯着过要会能可，。、；：！？（）《》“”‘’,.;:!?()")


@dataclass(frozen=True)
class Term:
    zh: str
    en: tuple[str, ...]
    category: str

    @property
    def optional(self) -> bool:
        return self.category in OPTIONAL_CATEGORIES


@dataclass
class Segment:
    text: str
    term: Term | None  # None for unknown Chinese text


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


class Glossary:
    def __init__(self, paths: list[Path] | None = None):
        self.terms: dict[str, Term] = {}
        for path in paths or [BASE_GLOSSARY, USER_GLOSSARY]:
            if path.exists():
                self._load(path)
        for word in IGNORE_WORDS:
            self.terms.setdefault(word, Term(word, (), "ignore"))
        self.max_len = max(len(k) for k in self.terms)

    def _load(self, path: Path) -> None:
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                en = tuple(e.strip().lower() for e in (row.get("en") or "").split("|") if e.strip())
                category = (row.get("category") or "component").strip()
                if category == "ignore":
                    en = ("_ignore_",)
                for zh in (row.get("zh") or "").split("|"):
                    zh = zh.strip()
                    if zh and en:
                        self.terms[zh.lower()] = Term(zh, en, category)

    def segment(self, text: str) -> list[Segment]:
        """Forward maximum matching. ASCII-only parts of keys must sit on word boundaries."""
        lower = text.lower()
        out, unknown, i = [], "", 0
        while i < len(text):
            term = self._match_at(lower, i)
            if term:
                if unknown:
                    out.append(Segment(unknown, None))
                    unknown = ""
                if term.category != "ignore":
                    out.append(Segment(text[i:i + len(term.zh)], term))
                i += len(term.zh)
                continue
            ch = text[i]
            if CJK_RE.match(ch) and ch not in STOP_CHARS:
                unknown += ch
            elif unknown:
                out.append(Segment(unknown, None))
                unknown = ""
            i += 1
        if unknown:
            out.append(Segment(unknown, None))
        return out

    def _match_at(self, lower: str, i: int) -> Term | None:
        if i > 0 and _is_ascii_word_char(lower[i]) and _is_ascii_word_char(lower[i - 1]):
            return None
        for n in range(min(self.max_len, len(lower) - i), 0, -1):
            term = self.terms.get(lower[i:i + n])
            if not term:
                continue
            end = i + n
            if _is_ascii_word_char(lower[end - 1]) and end < len(lower) and _is_ascii_word_char(lower[end]):
                continue
            return term
        return None

    def strip_matched(self, text: str) -> str:
        """Remove glossary-matched spans and Chinese text, leaving the remaining English/code text."""
        lower, out, i = text.lower(), [], 0
        while i < len(text):
            term = self._match_at(lower, i)
            if term:
                out.append(" ")
                i += len(term.zh)
            else:
                out.append(" " if CJK_RE.match(text[i]) else text[i])
                i += 1
        return "".join(out)
