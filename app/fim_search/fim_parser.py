"""Parse Boeing 737 FIM PDF files into structured tasks and index tables."""
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

FOOTER_MARK = "737-600/700/800/900\nFAULT ISOLATION MANUAL"
TASK_REF_RE = re.compile(r"^(\d{2}-\d{2}) TASK (\d{3})$")
FAULT_CODE_RE = re.compile(r"^(\d{3} \d{3} \d{2})$")
CABIN_CODE_RE = re.compile(r"^([A-Z][0-9A-Z]{2} [0-9A-Z]{2} \S+)$")
SECTION_HEAD_RE = re.compile(r"^([A-H])\.\n(.+)$", re.M)
AMM_REF_RE = re.compile(r"AMM\s+TASK\s+(\d{2}-\d{2}-\d{2}-\d{3}-\d{3}(?:-[A-Z0-9]{3})?)")
FIM_REF_RE = re.compile(r"(?<!AMM )(?<!-)\b(\d{2}-\d{2}) TASK (\d{3})\b")
DOC_REF_RE = re.compile(r"\b(WDM|SSM)\s+(\d{2}-\d{2}-\d{2}(?:-\d+)?)")
NO_REFERENCE = "REFERENCE NOT AVAILABLE"
INDEX_HEADERS = {"FAULT CODE", "FAULT DESCRIPTION", "GO TO FIM TASK", "LRU/SYSTEM",
                 "MAINTENANCE MESSAGE", "(location ---)"}
SECTION_KEYS = [
    ("description", ("Description", "Desciption")),
    ("possible_causes", ("Possible Cause",)),
    ("circuit_breakers", ("Circuit Breaker",)),
    ("related_data", ("Related Data",)),
    ("initial_evaluation", ("Initial Evaluation",)),
    ("procedure", ("Fault Isolation", "BITE Procedure", "Procedure")),
    ("repair_confirmation", ("Repair Confirmation",)),
    ("general", ("General",)),
]


def split_page(text: str) -> tuple[str, str]:
    """Return (body, effectivity) of a page with the standard footer removed."""
    pos = text.rfind(FOOTER_MARK)
    if pos < 0:
        return text, ""
    body, footer = text[:pos], text[pos:]
    m = re.search(r"EFFECTIVITY\n(.*)$", footer, re.S)
    return body, " ".join(m.group(1).split()) if m else ""


def squash(text: str) -> str:
    return " ".join(text.split())


@dataclass
class Task:
    ref: str
    task_code: str
    chapter: str
    section: str
    number: str
    kind: str
    title: str
    file: str
    start_page: int
    end_page: int = 0
    effectivity: list[str] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)
    possible_causes: list[str] = field(default_factory=list)
    circuit_breakers: list[dict] = field(default_factory=list)
    amm_refs: list[str] = field(default_factory=list)
    fim_refs: list[str] = field(default_factory=list)
    doc_refs: list[str] = field(default_factory=list)
    body: str = ""
    warnings: list[str] = field(default_factory=list)

    def section_text(self, key: str) -> str:
        return self.sections.get(key, "")


@dataclass
class IndexRow:
    kind: str  # fault_code | cabin_fault_code | maint_msg
    code: str
    description: str
    task_ref: str  # "21-27 TASK 805" or "AIRLINE METHOD" etc.
    lru: str
    file: str
    page: int


def section_key(heading: str) -> str | None:
    for key, prefixes in SECTION_KEYS:
        if heading.startswith(prefixes):
            return key
    return None


def parse_numbered_items(text: str) -> list[str]:
    parts = re.split(r"^\(\d+\)\n", text, flags=re.M)
    return [squash(p) for p in parts[1:] if p.strip()]


def parse_circuit_breakers(text: str) -> list[dict]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    rows, panel, i = [], "", 0
    while i < len(lines):
        quad = lines[i:i + 4]
        if (len(quad) == 4 and re.fullmatch(r"[A-Z]{1,2}", quad[0])
                and re.fullmatch(r"\d{1,2}", quad[1]) and re.fullmatch(r"C\d{4,5}", quad[2])):
            rows.append({"panel": panel, "row": quad[0], "col": quad[1],
                         "number": quad[2], "name": quad[3]})
            i += 4
            continue
        if lines[i] not in ("Row", "Col", "Number", "Name") and not lines[i].startswith("("):
            if not re.match(r"These are the", lines[i]):
                panel = lines[i]
        i += 1
    return rows


def fill_task_fields(task: Task, text: str) -> None:
    task.body = text
    heads = list(SECTION_HEAD_RE.finditer(text))
    for i, m in enumerate(heads):
        key = section_key(m.group(2).strip())
        if not key:
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        chunk = text[m.end():end].strip()
        task.sections[key] = (task.sections.get(key, "") + "\n" + chunk).strip()
    task.possible_causes = parse_numbered_items(task.section_text("possible_causes"))
    task.circuit_breakers = parse_circuit_breakers(task.section_text("circuit_breakers"))
    flat = squash(text)
    task.amm_refs = sorted(set(AMM_REF_RE.findall(flat)))
    task.fim_refs = sorted({f"{s} TASK {n}" for s, n in FIM_REF_RE.findall(flat)} - {task.ref})
    task.doc_refs = sorted({f"{d} {n}" for d, n in DOC_REF_RE.findall(flat)})
    if not (task.sections.get("description") or task.sections.get("general")):
        task.warnings.append("no description section in manual")


def parse_task_entry(title: str, section: str, chapter: str, file: str, page: int) -> Task:
    head, _, rest = title.partition(" - ")
    if head.startswith("BITE Task"):
        task_code = head.split()[-1]
        number = task_code.split("-")[4]
        kind = "bite"
    else:
        number = head.split()[-1]
        task_code = f"{section}-00-810-{number}"
        kind = "fault_isolation"
    return Task(ref=f"{section} TASK {number}", task_code=task_code, chapter=chapter,
                section=section, number=number, kind=kind, title=rest.strip(),
                file=file, start_page=page)


def parse_index_pages(pages: list[tuple[int, str]], kind: str, file: str) -> tuple[list[IndexRow], list[str]]:
    rows, unparsed = [], []
    code_re = CABIN_CODE_RE if kind == "cabin_fault_code" else FAULT_CODE_RE
    for pno, text in pages:
        if "SHORT NAME" in text[:200]:
            continue  # LRU -> chapter lookup page
        buf: list[str] = []
        for line in (ln.strip() for ln in text.splitlines()):
            if not line or line in INDEX_HEADERS:
                continue
            if kind != "maint_msg" and code_re.match(line) and buf and code_re.match(buf[0]):
                # Previous entry had no "GO TO FIM TASK" line, e.g. "Reference Not Currently Available".
                desc = squash(" ".join(buf[1:]))
                ref = NO_REFERENCE if desc.endswith("Reference Not Currently Available") else ""
                if not ref:
                    unparsed.append(f"p{pno}: no task ref: {buf}")
                desc = desc.removesuffix("Reference Not Currently Available").strip()
                rows.append(IndexRow(kind, buf[0], desc, ref, "", file, pno))
                buf = []
            if TASK_REF_RE.match(line) or line == "AIRLINE METHOD":
                if kind == "maint_msg":
                    if len(buf) >= 2:
                        rows.append(_msg_row(buf, line, file, pno))
                    else:
                        unparsed.append(f"p{pno}: {buf} -> {line}")
                elif buf and code_re.match(buf[0]):
                    rows.append(IndexRow(kind, buf[0], squash(" ".join(buf[1:])), line, "", file, pno))
                else:
                    unparsed.append(f"p{pno}: {buf} -> {line}")
                buf = []
            else:
                buf.append(line)
        if buf and kind != "maint_msg" and any(code_re.match(b) for b in buf):
            unparsed.append(f"p{pno} leftover: {buf[:6]}")
    return rows, unparsed


def _msg_row(buf: list[str], ref: str, file: str, pno: int) -> IndexRow:
    lru, message = buf[0], squash(" ".join(buf[1:]))
    m = re.match(r"^(\d{2}-\d{5})\s+(.*)$", message)
    code, message = (m.group(1), m.group(2)) if m else ("", message)
    return IndexRow("maint_msg", code, message, ref, lru, file, pno)


@dataclass
class ChapterResult:
    file: str
    tasks: list[Task]
    index_rows: list[IndexRow]
    unparsed: list[str]


def parse_chapter(path: Path) -> ChapterResult:
    doc = pymupdf.open(path)
    pages = [split_page(p.get_text()) for p in doc]
    toc = doc.get_toc()
    file = path.name
    chapter = re.match(r"Chapter (\S+)", toc[0][1]).group(1)
    tasks, rows, unparsed = [], [], []
    section = ""
    for i, (lvl, title, page) in enumerate(toc):
        next_page = toc[i + 1][2] if i + 1 < len(toc) else len(doc)
        if lvl == 2 and title.startswith("Section"):
            section = title.split()[1]
        elif lvl == 2 and title.endswith(("Fault Code Index", "Maintenance Message Index")):
            kind = "fault_code" if title.endswith("Fault Code Index") else "maint_msg"
            span = [(p, pages[p - 1][0]) for p in range(page, max(page, next_page - 1) + 1)]
            r, u = parse_index_pages(span, kind, file)
            rows += r
            unparsed += u
        elif lvl == 4:
            task = parse_task_entry(title, section, chapter, file, page)
            extract_task_text(task, pages, page, next_page)
            tasks.append(task)
    return ChapterResult(file, tasks, rows, unparsed)


def extract_task_text(task: Task, pages: list[tuple[str, str]], start: int, next_start: int) -> None:
    offsets, chunks = [], []
    pos = 0
    for p in range(start, max(start, next_start) + 1):
        if p > len(pages):
            break
        offsets.append((pos, p))
        chunks.append(pages[p - 1][0])
        pos += len(chunks[-1]) + 1
    joined = "\n".join(chunks)
    m = re.search(rf"^{task.number}\.\s", joined, re.M)
    if not m:
        task.warnings.append("task heading not found")
        begin = 0
    else:
        begin = m.start()
    end_m = re.compile(r"^END OF TASK\s*$", re.M).search(joined, begin)
    if end_m:
        end = end_m.end()
    else:
        task.warnings.append("END OF TASK not found")
        end = len(joined)
    task.end_page = max(p for off, p in offsets if off <= max(begin, end - 1))
    task.effectivity = sorted({pages[p - 1][1] for p in range(start, task.end_page + 1) if pages[p - 1][1]})
    fill_task_fields(task, joined[begin:end])


def parse_front_matter(path: Path) -> tuple[list[dict], list[IndexRow], list[str]]:
    doc = pymupdf.open(path)
    toc = doc.get_toc()
    aircraft, rows, unparsed = [], [], []
    for i, (lvl, title, page) in enumerate(toc):
        next_page = toc[i + 1][2] if i + 1 < len(toc) else len(doc) + 1
        if title == "Effective Aircraft":
            for p in range(page, next_page):
                lines = [ln.strip() for ln in doc[p - 1].get_text().splitlines()]
                for j, ln in enumerate(lines):
                    if re.fullmatch(r"737-\w+", ln) and j + 6 < len(lines):
                        model, op, eff, block, serial, line_no, reg = lines[j:j + 7]
                        aircraft.append({"model": model, "operator": op, "effectivity": eff,
                                         "block_number": block, "serial": serial,
                                         "line_number": line_no, "registration": reg})
        elif title == "Cabin Fault Code Index":
            span = [(p, split_page(doc[p - 1].get_text())[0]) for p in range(page, next_page)]
            r, u = parse_index_pages(span, "cabin_fault_code", path.name)
            rows += r
            unparsed += u
    return aircraft, rows, unparsed
