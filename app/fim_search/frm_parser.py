"""Parse the FRM (Fault Reporting Manual) Observed Faults section.

The section is an alphabetical list of crew-style fault descriptions, each mapped
to a fault code, in a three-level layout: main entry / bullet condition / dash variant.
Indentation (x0) carries the hierarchy: ~36 main, ~45 bullet, ~54 dash or wrap,
codes sit at x0~314 after a run of dot leaders.
"""
import json
import re
import time
from pathlib import Path

import pymupdf

CODE_RE = re.compile(r"^(\d{3}) (\d{3}) (\d{2})$")
DOTS_RE = re.compile(r"\s*(\.\s*)+$")
JUNK_RE = re.compile(
    r"^(?:FAULT DESCRIPTION|FAULT CODE|737-[\d/]+|FAULT REPORTING MANUAL|OBSERVED FAULTS|Page \d+"
    r"|D633A113[A-Z0-9-]*|[A-Z]|ECCN .+|EFFECTIVITY|[A-Z0-9]{2,4} ALL"
    r"|\w{3} \d{2}/\d{4}|.)$", re.S)


def clean(text: str) -> str:
    return DOTS_RE.sub("", text).strip()


def parse_observed_faults(pdf_path) -> tuple[list[dict], int]:
    """-> (entries, unparsed code-line count). Each entry: description, code, page (1-based pdf page)."""
    doc = pymupdf.open(pdf_path)
    toc = {t.strip(): p for lvl, t, p in doc.get_toc()}
    start = toc.get("Observed Faults", 21) - 1
    end = toc.get("Cabin Faults", doc.page_count) - 1
    entries, orphaned = [], 0
    main, bullet, dash = None, None, None  # current hierarchy text fragments
    main_open = False  # main fragment awaits completion (no entry emitted / no bullet since it appeared)

    def target():
        return dash if dash is not None else bullet if bullet is not None else main

    for pno in range(start, end):
        lines = []
        for b in doc[pno].get_text("dict")["blocks"]:
            for line in b.get("lines", []):
                text = "".join(s["text"] for s in line["spans"]).rstrip()
                if len(text.strip()) > 1 and not JUNK_RE.match(text.strip()):
                    lines.append((line["bbox"][1], line["bbox"][0], text.strip()))
        for y, x0, text in sorted(lines):
            m = CODE_RE.match(text)
            if m and x0 > 280:
                if main:
                    parts = [main] + ([bullet] if bullet else []) + ([dash] if dash else [])
                    entries.append({"description": ", ".join(parts), "code": text, "page": pno + 1})
                else:
                    orphaned += 1
                dash = None
                main_open = False
                continue
            stripped = clean(text)
            if not stripped:  # pure dot leaders
                continue
            has_dots = bool(DOTS_RE.search(text))
            if x0 < 41 and not text.startswith(("•", "-")):
                frag = stripped.removesuffix("(continued)").strip()
                if has_dots:
                    # A main-level line carrying the code completes the entry; it may be the
                    # wrapped continuation of a multi-line main fragment.
                    if main_open and main:
                        main = f"{main} {frag}"
                    else:
                        main = frag
                    bullet, dash = None, None
                    main_open = True  # emission at the code line clears it
                else:
                    main = frag
                    bullet, dash = None, None
                    main_open = True
            elif text.startswith("•"):
                bullet = stripped.lstrip("• ").strip()
                dash = None
                main_open = False
            elif text.startswith("-"):
                dash = stripped.lstrip("- ").strip()
            elif x0 < 280:  # continuation of the innermost open fragment
                if dash is not None:
                    dash += " " + stripped
                elif bullet is not None:
                    bullet += " " + stripped
                elif main is not None:
                    main += " " + stripped
    doc.close()
    return entries, orphaned


def build_frm_index(manual_dir, out_dir) -> dict:
    manual_dir, out_dir = Path(manual_dir), Path(out_dir)
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(manual_dir.glob("FRM_*.PDF")) or sorted(manual_dir.glob("*.PDF"))
    entries = []
    for pdf in pdfs[:1]:
        entries, _ = parse_observed_faults(pdf)
    (out_dir / "frm_entries.json").write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    return {"frm_entries": len(entries), "parse_seconds": round(time.time() - t0)}


def load_index(data_dir) -> list[dict]:
    path = Path(data_dir) / "frm_entries.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
