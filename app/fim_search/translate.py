"""Rough English -> Chinese term annotation using the glossary in reverse (no model involved)."""
import csv
import re

from .glossary import BASE_GLOSSARY, USER_GLOSSARY

MAX_PHRASE_WORDS = 6
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/'.-]*|[^\sA-Za-z0-9]+")
# Function words that read better in Chinese than left in English.
FUNCTION_WORDS = {"or": "或", "and": "和", "with": "，", "when": "，当", "during": "期间",
                  "the": "", "a": "", "an": "", "is": "", "are": "", "to": "", "of": "的", "at": "在",
                  "in": "在", "on": "在"}


def _norm(word: str) -> str:
    return word.lower().strip(".,;:()")


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


class Translator:
    def __init__(self, paths=(BASE_GLOSSARY, USER_GLOSSARY)):
        # phrase -> (source priority, variant position in its row, row order, display Chinese).
        # User glossary rows win over base rows; within a file the earliest row wins.
        best: dict[tuple[str, ...], tuple[int, int, int, str]] = {}
        order = 0
        for priority, path in sorted(enumerate(paths), key=lambda x: -x[0]):
            if not path.exists():
                continue
            with path.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    order += 1
                    if (row.get("category") or "").strip() == "ignore":
                        continue
                    zh = (row.get("zh") or "").split("|")[0].strip()
                    for pos, en in enumerate(e.strip() for e in (row.get("en") or "").split("|")):
                        # Skip one- and two-letter variants such as "l", "r", "ac": too ambiguous.
                        if not zh or len(en) < 3:
                            continue
                        words = tuple(_singular(_norm(w)) for w in en.split())
                        candidate = (-priority, pos, order, zh)
                        if words not in best or candidate < best[words]:
                            best[words] = candidate
        self.phrases = {k: v[3] for k, v in best.items()}

    def translate(self, text: str) -> str:
        tokens = TOKEN_RE.findall(text)
        out, i = [], 0
        while i < len(tokens):
            match = None
            for n in range(min(MAX_PHRASE_WORDS, len(tokens) - i), 0, -1):
                key = tuple(_singular(_norm(t)) for t in tokens[i:i + n])
                # Keep short upper-case panel words (OFF, ON, AUTO) as printed on the panel.
                if n == 1 and tokens[i].isupper() and len(tokens[i]) <= 4:
                    continue
                if key in self.phrases:
                    match = (n, self.phrases[key])
                    break
            if match:
                out.append(match[1])
                i += match[0]
                continue
            word = tokens[i]
            out.append(FUNCTION_WORDS.get(word.lower(), word))
            i += 1
        return self._join(out)

    @staticmethod
    def _join(parts: list[str]) -> str:
        text = ""
        for p in parts:
            if not p:
                continue
            ascii_edge = text and text[-1].isascii() and text[-1].isalnum() and p[0].isascii() and p[0].isalnum()
            text += (" " if ascii_edge else "") + p
        return re.sub(r"\s+", " ", text).strip(" ，")
