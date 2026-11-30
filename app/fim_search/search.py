"""Query parsing and retrieval over data/fim.db."""
import json
import re
import sqlite3
from dataclasses import dataclass, field

from .glossary import CJK_RE, Glossary

FAULT_CODE_RE = re.compile(r"(?<![\d-])(\d{3})\s?(\d{3})\s?(\d{2})(?![\d-])")
CABIN_CODE_RE = re.compile(r"\b([A-Z][0-9][0-9A-Z])\s?([0-9A-Z]{2})\b")
MSG_CODE_RE = re.compile(r"(?<![\d-])(\d{2}-\d{5})(?![\d-])")
FIM_TASK_RE = re.compile(
    r"(?<![\d-])(\d{2}-\d{2})(?:-00-810-|\s*TASK\s*|\s+)(\d{3})(?:-F\d{2})?(?![\d-])", re.I)
AMM_TASK_RE = re.compile(r"(?<![\d-])(\d{2}-\d{2}-\d{2}-\d{3}-\d{3}(?:-[A-Z0-9]{3})?)(?![\d-])", re.I)
CB_RE = re.compile(r"\b(C\d{5})\b", re.I)
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/#.]*")
STOPWORDS = {
    "a", "an", "the", "is", "are", "be", "on", "in", "at", "of", "to", "and", "or", "with",
    "for", "it", "does", "do", "not", "no", "when", "from", "by", "as", "this", "that",
    "will", "would", "can", "cannot", "can't", "won't", "doesn't", "don't", "has", "have", "was",
}
VECTOR_CANDIDATES = 400  # passages considered from the vector search
# The more Chinese text the glossary could not map, the less the keyword lists can be trusted
# and the more weight goes to the (cross-lingual) vector lists.
KEYWORD_DAMPING = 0.9
VECTOR_BOOST = 5.0
# Colloquial negations -> the FIM wording "does not".
NEGATION_RE = re.compile(
    r"\b(?:will not|won'?t|doesn'?t|did not|didn'?t|cannot|can'?t|can not|fails? to|failed to)\b", re.I)
# Fusion weights for each ranked list (reciprocal rank fusion).
RRF_K = 60
LIST_WEIGHTS = {"phrase": 1.5, "headline_all": 1.5, "headline_most": 0.6, "all_terms": 1.0,
                "headline_any": 0.8, "any_term": 0.5, "vector_en": 0.5, "vector_raw": 1.0, "zh_title": 1.5}
MATCH_KINDS = {"vector_en": "semantic", "vector_raw": "semantic", "zh_title": "zh_title"}
# Proofread Chinese titles: minimum share of the query's Chinese bigrams found in the title.
ZH_TITLE_MIN_OVERLAP = 0.4
HEADLINE_COLUMNS = "{title index_text}"
FTS_WEIGHTS = "10.0, 8.0, 4.0, 3.0, 1.0"  # title, index_text, description, causes, body
EXACT_SCORE = 100.0
# BITE procedures are long and match many words; prefer the specific fault isolation task.
BITE_TEXT_FACTOR = 0.6
# A task the user confirmed before for an identical or very similar query.
FEEDBACK_SCORE = 0.06
FEEDBACK_MIN_SIM = 0.75
# A title whose polarity ("... Not ...") differs from the query's is less likely to be the one.
# Applied only when every term group is clearly positive or negative (no mixed variants).
POLARITY_MISMATCH_FACTOR = 0.6
NOT_RE = re.compile(r"\bnot\b", re.I)


def _bigrams(text: str) -> set[str]:
    chars = "".join(CJK_RE.findall(text))
    return {chars[i:i + 2] for i in range(len(chars) - 1)}


@dataclass
class Match:
    kind: str  # fault_code | cabin_fault_code | maint_msg | fim_task | amm_ref | circuit_breaker | text
    detail: str


@dataclass
class Hit:
    task_id: int
    ref: str
    task_code: str
    title: str
    file: str
    start_page: int
    end_page: int
    effectivity: list[str]
    applicability: str = "applicable"  # applicable | conditional | not_applicable | unknown
    score: float = 0.0
    matches: list[Match] = field(default_factory=list)


@dataclass
class TermGroup:
    source: str  # original text in the query (Chinese term or English word)
    variants: tuple[str, ...]  # English phrases, any of which may match
    required: bool = True


@dataclass
class SearchResult:
    query: str
    detected: list[Match]
    hits: list[Hit]
    airline_method: list[Match]  # index entries without a FIM task ("AIRLINE METHOD" / no reference)
    groups: list[TermGroup] = field(default_factory=list)  # how the text part was understood
    unknown: list[str] = field(default_factory=list)  # Chinese text not in the glossary
    hidden: int = 0  # hits removed because they do not apply to the selected aircraft


def connect(db_path) -> sqlite3.Connection:
    db = sqlite3.connect(db_path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    return db


def resolve_effectivity(db: sqlite3.Connection, aircraft: str | None) -> str | None:
    """Map a registration (B-208V / 208V) or effectivity code (001) to the effectivity code."""
    if not aircraft:
        return None
    a = aircraft.strip().upper()
    for row in db.execute("SELECT effectivity, registration FROM aircraft"):
        if a in (row["effectivity"], row["registration"], row["registration"].replace("B-", "")):
            return row["effectivity"]
    raise ValueError(f"unknown aircraft: {aircraft}")


def applicability(effectivity: list[str], eff_code: str | None) -> str:
    if not eff_code:
        return "applicable"
    if not effectivity:
        return "unknown"
    code = int(eff_code)
    statuses = []
    for text in effectivity:
        m = re.match(r"[A-Z0-9]{2,5}\s+(ALL|[\d\s,\-]+)(.*)$", text)
        if not m:
            statuses.append("unknown")
            continue
        spec, qualifier = m.group(1).strip(), m.group(2).strip(" ;")
        hit = spec == "ALL" or any(
            int(a) <= code <= int(b or a)
            for a, b in re.findall(r"(\d{3})(?:-(\d{3}))?", spec))
        statuses.append(("conditional" if qualifier else "applicable") if hit else "not_applicable")
    for status in ("applicable", "conditional", "unknown"):
        if status in statuses:
            return status
    return "not_applicable"


def detect_codes(query: str) -> list[tuple[str, str]]:
    """Find code-like tokens in the query. Returns (kind, normalized value) pairs."""
    found, consumed = [], query
    for kind, regex, norm in (
        ("amm_ref", AMM_TASK_RE, lambda m: m.group(1).upper()),
        ("fim_task", FIM_TASK_RE, lambda m: f"{m.group(1)} TASK {m.group(2)}"),
        ("maint_msg", MSG_CODE_RE, lambda m: m.group(1)),
        ("fault_code", FAULT_CODE_RE, lambda m: " ".join(m.groups())),
        ("circuit_breaker", CB_RE, lambda m: m.group(1).upper()),
        ("cabin_fault_code", CABIN_CODE_RE, lambda m: " ".join(m.groups()).upper()),
    ):
        for m in regex.finditer(consumed):
            value = norm(m)
            if kind == "amm_ref" and "-810-" in value:
                kind_, value = "fim_task", f"{value[:5]} TASK {value[13:16]}"
                found.append((kind_, value))
            else:
                found.append((kind, value))
            consumed = consumed[:m.start()] + " " * (m.end() - m.start()) + consumed[m.end():]
    return found


class Searcher:
    def __init__(self, db: sqlite3.Connection | None = None, glossary: Glossary | None = None,
                 model: str | None = None, use_vectors: bool = True, db_path=None):
        if db is None:
            from .editions import active_db_path
            path = db_path or active_db_path()
            if path is None:
                raise RuntimeError("还没有导入任何手册，请先在网页上导入现行有效的 FIM 手册")
            db = connect(path)
        self.db = db
        if db_path is None:
            row = self.db.execute("PRAGMA database_list").fetchone()
            from pathlib import Path
            db_path = Path(row[2])
        self.data_dir = db_path.parent
        self.glossary = glossary or Glossary()
        self.vectors = self._load_vectors(model) if use_vectors else None
        self.frm = self._load_frm() if use_vectors else None
        self.zh_titles: dict[str, str] = {}  # task ref -> proofread Chinese title
        self._feedback_entries: list[tuple[str, str]] = []
        self._feedback_vectors = None  # (matrix, entries) lazily embedded past queries

    def _load_frm(self):
        """(embedder, matrix, rows) for the active FRM edition, rows carry the resolved task id."""
        try:
            from .editions import active_edition, data_dir
            ed = active_edition("frm")
            if not ed or ed["status"] != "ready":
                return None
            path = data_dir(ed["key"])
            import numpy as np
            from .embedder import DEFAULT_MODEL, MODELS, Embedder
            from .frm_parser import load_index
            spec = MODELS[DEFAULT_MODEL]
            entries, vec_path = load_index(path), path / f"vectors_frm.npz"
            if not (entries and vec_path.exists() and spec.available):
                return None
            vectors = np.load(vec_path)["vectors"]
            if len(vectors) != len(entries):
                return None
            # Bridge each crew report to the FIM task through its fault code.
            code_to_task = {}
            for r in self.db.execute("SELECT code, task_id FROM index_entries WHERE kind = 'fault_code' AND task_id IS NOT NULL"):
                code_to_task.setdefault(r["code"], r["task_id"])
            rows = [(e["description"], e["code"], code_to_task.get(e["code"])) for e in entries]
            return Embedder(spec), vectors, rows
        except Exception:
            return None

    def _load_vectors(self, model: str | None):
        """Return (embedder, matrix, task_ids) or None when the model or vectors are missing."""
        import numpy as np
        from .embedder import DEFAULT_MODEL, MODELS, Embedder
        spec = MODELS[model or DEFAULT_MODEL]
        vectors_path = self.data_dir / f"vectors_{spec.name}.npz"
        if not (spec.available and vectors_path.exists()):
            return None
        data = np.load(vectors_path)
        ids = dict(self.db.execute("SELECT ref, id FROM tasks"))
        task_ids = np.array([ids.get(r, -1) for r in data["task_refs"]])
        return Embedder(spec), data["vectors"], task_ids

    def search(self, query: str, aircraft: str | None = None, limit: int = 20,
               include_not_applicable: bool = False) -> SearchResult:
        eff_code = resolve_effectivity(self.db, aircraft)
        codes = detect_codes(query)
        hits: dict[int, Hit] = {}
        airline_method: list[Match] = []
        detected = [Match(k, v) for k, v in codes]

        for kind, value in codes:
            for task_id, match in self._exact(kind, value, airline_method):
                self._add(hits, task_id, EXACT_SCORE, match)

        groups, unknown = self.understand(self._strip_codes(query, codes))
        polarity = [{bool(NOT_RE.search(v)) for v in g.variants} for g in groups]
        check_polarity = all(len(p) == 1 for p in polarity)
        query_negative = any(True in p for p in polarity)
        lists = self._text_lists(groups, phrase=None if CJK_RE.search(query) else query)
        vector_lists = self._vector_lists(query, groups, unknown) | self._zh_title_list(query)
        uncovered = self._uncovered_ratio(groups, unknown)
        weights = {name: LIST_WEIGHTS[name] * (1 - KEYWORD_DAMPING * uncovered) for name in lists}
        weights |= {name: LIST_WEIGHTS[name] + VECTOR_BOOST * uncovered for name in vector_lists}
        for name, ranked in (lists | vector_lists).items():
            for rank, (task_id, kind, title, snippet) in enumerate(ranked):
                factor = BITE_TEXT_FACTOR if kind == "bite" else 1.0
                if check_polarity and name in lists and bool(NOT_RE.search(title)) != query_negative:
                    factor *= POLARITY_MISMATCH_FACTOR
                self._add(hits, task_id, factor * weights[name] / (RRF_K + rank + 1),
                          Match(MATCH_KINDS.get(name, "text"), snippet) if rank < 50 else None)

        for task_id, (sim, src_query) in self._feedback_scores(query).items():
            self._add(hits, task_id, sim ** 4 * FEEDBACK_SCORE,
                      Match("feedback", f"以往查询「{src_query[:40]}」确认的正确答案"))

        ordered = sorted(hits.values(), key=lambda h: -h.score)
        for h in ordered:
            h.applicability = applicability(h.effectivity, eff_code)
        shown = ordered if include_not_applicable else [h for h in ordered if h.applicability != "not_applicable"]
        hidden = sum(h.applicability == "not_applicable" for h in ordered[:limit])
        return SearchResult(query, detected, shown[:limit], airline_method, groups, unknown, hidden)

    def _add(self, hits: dict[int, Hit], task_id: int, score: float, match: Match | None) -> None:
        hit = hits.get(task_id)
        if hit is None:
            row = self.db.execute(
                "SELECT id, ref, task_code, title, file, start_page, end_page, effectivity"
                " FROM tasks WHERE id = ?", (task_id,)).fetchone()
            hit = hits[task_id] = Hit(row["id"], row["ref"], row["task_code"], row["title"],
                                      row["file"], row["start_page"], row["end_page"],
                                      json.loads(row["effectivity"]))
        hit.score += score
        if match and not any(m.kind == match.kind for m in hit.matches if match.kind in MATCH_KINDS.values() or match.kind == "text"):
            hit.matches.append(match)

    def _exact(self, kind: str, value: str, airline_method: list[Match]):
        db = self.db
        if kind in ("fault_code", "maint_msg", "cabin_fault_code"):
            sql = "SELECT * FROM index_entries WHERE kind = ? AND code LIKE ?"
            pattern = value + "%" if kind == "cabin_fault_code" else value
            for r in db.execute(sql, (kind, pattern)):
                m = Match(kind, f"{r['code']} {r['lru']} {r['description']}".replace("  ", " "))
                if r["task_id"]:
                    yield r["task_id"], m
                else:
                    airline_method.append(Match(kind, f"{m.detail} -> {r['task_ref']}"))
        elif kind == "fim_task":
            for r in db.execute("SELECT id FROM tasks WHERE ref = ?", (value,)):
                yield r["id"], Match(kind, value)
        elif kind == "amm_ref":
            for r in db.execute("SELECT t.id FROM tasks t, json_each(t.amm_refs) j"
                                " WHERE j.value LIKE ?", (value + "%",)):
                yield r["id"], Match(kind, f"引用 AMM TASK {value}")
        elif kind == "circuit_breaker":
            for r in db.execute("SELECT t.id, j.value FROM tasks t, json_each(t.circuit_breakers) j"
                                " WHERE json_extract(j.value, '$.number') = ?", (value,)):
                cb = json.loads(r["value"])
                yield r["id"], Match(kind, f"{cb['number']} {cb['name']} ({cb['panel']} {cb['row']}{cb['col']})")

    @staticmethod
    def _strip_codes(query: str, codes: list[tuple[str, str]]) -> str:
        if not codes:
            return query
        for regex in (AMM_TASK_RE, FIM_TASK_RE, MSG_CODE_RE, FAULT_CODE_RE, CB_RE, CABIN_CODE_RE):
            query = regex.sub(" ", query)
        return query

    def understand(self, text: str) -> tuple[list[TermGroup], list[str]]:
        """Split free text into term groups: glossary terms for Chinese, single words for English."""
        groups, unknown = [], []
        for seg in self.glossary.segment(text):
            if seg.term:
                groups.append(TermGroup(seg.text, seg.term.en, not seg.term.optional))
            else:
                unknown.append(seg.text)
        english = NEGATION_RE.sub("does not", self.glossary.strip_matched(text))
        for w in (w.strip(".").lower() for w in WORD_RE.findall(english)):
            if w and w not in STOPWORDS:
                groups.append(TermGroup(w, (w,)))
        return groups, unknown

    def _text_lists(self, groups: list[TermGroup], phrase: str | None) -> dict[str, list[tuple[int, str]]]:
        if not groups:
            return {}
        quote = lambda w: '"' + w.replace('"', "") + '"'
        expr = lambda g: "(" + " OR ".join(quote(v) for v in g.variants) + ")"
        required = [g for g in groups if g.required] or groups
        any_term = " OR ".join(expr(g) for g in groups)
        all_terms = " AND ".join(expr(g) for g in required)
        queries = {"any_term": any_term, "headline_any": f"{HEADLINE_COLUMNS} : ({any_term})",
                   "headline_all": f"{HEADLINE_COLUMNS} : ({all_terms})"}
        if len(required) > 1:
            queries["all_terms"] = all_terms
        lists = {}
        if len(required) > 2:
            # Tolerate one mistranslated term: AND of every subset that drops one group.
            subsets = [self._fts(f"{HEADLINE_COLUMNS} : ("
                                 + " AND ".join(expr(g) for g in required if g is not dropped) + ")")
                       for dropped in required]
            lists["headline_most"] = self._interleave(subsets)
        if phrase:
            words = [w.strip(".").lower() for w in WORD_RE.findall(NEGATION_RE.sub("does not", phrase))]
            if len(words) > 1:
                queries["phrase"] = quote(" ".join(words))
        return lists | {name: self._fts(q) for name, q in queries.items()}

    def _zh_title_list(self, query: str) -> dict[str, list[tuple]]:
        grams = _bigrams(query)
        if not grams or not self.zh_titles:
            return {}
        scored = []
        for ref, title in self.zh_titles.items():
            overlap = len(grams & _bigrams(title)) / len(grams)
            if overlap >= ZH_TITLE_MIN_OVERLAP:
                scored.append((overlap, ref, title))
        scored.sort(reverse=True)
        refs = [ref for _, ref, _ in scored]
        rows = {r["ref"]: r for r in self.db.execute(
            f"SELECT id, ref, kind, title FROM tasks WHERE ref IN ({','.join('?' * len(refs))})", refs)}
        return {"zh_title": [(rows[r]["id"], rows[r]["kind"], rows[r]["title"], t)
                             for _, r, t in scored if r in rows]}

    @staticmethod
    def _uncovered_ratio(groups: list[TermGroup], unknown: list[str]) -> float:
        """Share of query characters not explained by a required glossary term or English word."""
        covered = sum(len(g.source) for g in groups if g.required)
        total = sum(len(g.source) for g in groups) + sum(len(u) for u in unknown)
        return 1 - covered / total if total else 0.0

    def set_feedback(self, entries: list[tuple[str, str]]) -> None:
        """(query, ref) pairs confirmed by the user. Embedded lazily on first use."""
        self._feedback_entries = entries
        self._feedback_vectors = None

    def _feedback_scores(self, query: str) -> dict[int, tuple[float, str]]:
        """task_id -> (similarity, original query) for past answers similar enough to this query."""
        if not self._feedback_entries:
            return {}
        sims = {}
        norm = " ".join(query.split()).lower()
        remaining = []
        for q, ref in self._feedback_entries:
            if " ".join(q.split()).lower() == norm:
                sims[(q, ref)] = 1.0
            else:
                remaining.append((q, ref))
        if remaining and self.vectors:
            if self._feedback_vectors is None:
                embedder = self.vectors[0]
                self._feedback_vectors = embedder.embed_passages([q for q, _ in self._feedback_entries])
            import numpy as np
            mat = self._feedback_vectors
            qvec = self.vectors[0].embed_query(query)
            all_entries = self._feedback_entries
            for i, (q, ref) in enumerate(all_entries):
                if (q, ref) in sims:
                    continue
                sims[(q, ref)] = float(mat[i] @ qvec)
        # resolve refs to task ids, keeping the best similarity per task
        refs = {ref for _, ref in sims}
        rows = {r["ref"]: r["id"] for r in self.db.execute(
            f"SELECT id, ref FROM tasks WHERE ref IN ({','.join('?' * len(refs))})", list(refs))} if refs else {}
        out = {}
        for (q, ref), sim in sims.items():
            if sim < FEEDBACK_MIN_SIM or ref not in rows:
                continue
            tid = rows[ref]
            if tid not in out or sim > out[tid][0]:
                out[tid] = (sim, q)
        return out

    def frm_matches(self, query: str, limit: int = 5, min_sim: float = 0.6) -> list[dict]:
        """Best FRM crew reports for the query, each with the fault code and the FIM task it bridges to.
        Informational only: not part of ranking, so it cannot displace correct hits."""
        if not self.frm or len(query.strip()) < 4:
            return []
        embedder, matrix, rows = self.frm
        sims = matrix @ embedder.embed_query(query)
        out, seen = [], set()
        for i in sims.argsort()[::-1][:40]:
            desc, code, task_id = rows[int(i)]
            sim = float(sims[i])
            if sim < min_sim:
                break
            key = (code, desc[:40])
            if key in seen:
                continue
            seen.add(key)
            ref = None
            if task_id is not None:
                row = self.db.execute("SELECT ref FROM tasks WHERE id = ?", (task_id,)).fetchone()
                ref = row["ref"] if row else None
            out.append({"description": desc, "code": code, "sim": round(sim, 3), "task_id": task_id, "ref": ref})
            if len(out) >= limit:
                break
        return out

    def _vector_lists(self, query: str, groups: list[TermGroup], unknown: list[str]) -> dict[str, list[tuple]]:
        if not self.vectors or not (groups or unknown):
            return {}
        embedder, matrix, task_ids = self.vectors
        # The small model matches English to English far better than Chinese to English,
        # so the glossary translation is the main vector query.
        english = " ".join([g.variants[0] for g in groups] + unknown)
        texts = {"vector_en": english, "vector_raw": query}
        out = {}
        for name, text in texts.items():
            if LIST_WEIGHTS[name] <= 0 or (name == "vector_raw" and text == english):
                continue
            sims = matrix @ embedder.embed_query(text)
            ranked, seen = [], set()
            for i in sims.argsort()[::-1][:VECTOR_CANDIDATES]:
                tid = int(task_ids[i])
                if tid >= 0 and tid not in seen:
                    seen.add(tid)
                    ranked.append(tid)
            rows = {r["id"]: r for r in self.db.execute(
                f"SELECT id, kind, title FROM tasks WHERE id IN ({','.join('?' * len(ranked))})", ranked)}
            out[name] = [(tid, rows[tid]["kind"], rows[tid]["title"], f"{rows[tid]['title'][:80]}")
                         for tid in ranked]
        return out

    @staticmethod
    def _interleave(lists: list[list[tuple]]) -> list[tuple]:
        seen, out = set(), []
        for rank in range(max((len(x) for x in lists), default=0)):
            for lst in lists:
                if rank < len(lst) and lst[rank][0] not in seen:
                    seen.add(lst[rank][0])
                    out.append(lst[rank])
        return out

    def _fts(self, fts_query: str, limit: int = 200) -> list[tuple[int, str, str, str]]:
        sql = (f"SELECT f.rowid, t.kind, t.title, snippet(tasks_fts, -1, '[', ']', '…', 12) AS snip"
               f" FROM tasks_fts f JOIN tasks t ON t.id = f.rowid WHERE tasks_fts MATCH ?"
               f" ORDER BY bm25(tasks_fts, {FTS_WEIGHTS}) LIMIT ?")
        try:
            return [(r["rowid"], r["kind"], r["title"], " ".join(r["snip"].split()))
                    for r in self.db.execute(sql, (fts_query, limit))]
        except sqlite3.OperationalError:
            return []
