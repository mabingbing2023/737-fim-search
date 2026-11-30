"""Parse all FIM PDFs and write data/fim.db plus a parse quality report."""
import json
import sqlite3
import time
from collections import Counter

from .fim_parser import NO_REFERENCE, parse_chapter, parse_front_matter

SCHEMA = """
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    ref TEXT UNIQUE NOT NULL,
    task_code TEXT NOT NULL,
    chapter TEXT NOT NULL,
    section TEXT NOT NULL,
    number TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    title_zh TEXT,
    file TEXT NOT NULL,
    start_page INTEGER NOT NULL,
    end_page INTEGER NOT NULL,
    effectivity TEXT NOT NULL,
    description TEXT,
    possible_causes TEXT NOT NULL,
    circuit_breakers TEXT NOT NULL,
    amm_refs TEXT NOT NULL,
    fim_refs TEXT NOT NULL,
    doc_refs TEXT NOT NULL,
    sections TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE index_entries (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    code TEXT NOT NULL,
    description TEXT NOT NULL,
    lru TEXT NOT NULL,
    task_ref TEXT NOT NULL,
    task_id INTEGER REFERENCES tasks(id),
    file TEXT NOT NULL,
    page INTEGER NOT NULL
);
CREATE INDEX idx_entries_code ON index_entries(code);
CREATE INDEX idx_entries_task ON index_entries(task_id);
CREATE VIRTUAL TABLE tasks_fts USING fts5(
    title, index_text, description, causes, body,
    tokenize = "porter unicode61"
);
CREATE TABLE aircraft (
    effectivity TEXT PRIMARY KEY,
    model TEXT, operator TEXT, block_number TEXT, serial TEXT,
    line_number TEXT, registration TEXT
);
"""


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def build(manual_dir, out_dir) -> dict:
    """Parse one manual package into out_dir/fim.db (+ parse report). Returns summary stats."""
    from pathlib import Path
    manual_dir, out_dir = Path(manual_dir), Path(out_dir)
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)
    chapters = [parse_chapter(p) for p in sorted(manual_dir.glob("*.PDF")) if not p.name.startswith("FM_")]
    fm = sorted(manual_dir.glob("FM_*.PDF"))
    if not fm:
        raise ValueError("手册包里缺少 FM 前言文件（FM_*.PDF）")
    aircraft, cabin_rows, cabin_unparsed = parse_front_matter(fm[0])

    db_out = out_dir / "fim.db"
    tmp = db_out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    task_ids = {}
    for ch in chapters:
        for t in ch.tasks:
            cur = db.execute(
                "INSERT INTO tasks (ref, task_code, chapter, section, number, kind, title, file,"
                " start_page, end_page, effectivity, description, possible_causes, circuit_breakers,"
                " amm_refs, fim_refs, doc_refs, sections, body)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t.ref, t.task_code, t.chapter, t.section, t.number, t.kind, t.title, t.file,
                 t.start_page, t.end_page, dumps(t.effectivity),
                 t.sections.get("description") or t.sections.get("general", ""),
                 dumps(t.possible_causes), dumps(t.circuit_breakers), dumps(t.amm_refs),
                 dumps(t.fim_refs), dumps(t.doc_refs), dumps(t.sections), t.body))
            task_ids[t.ref] = cur.lastrowid
    rows = [r for ch in chapters for r in ch.index_rows] + cabin_rows
    db.executemany(
        "INSERT INTO index_entries (kind, code, description, lru, task_ref, task_id, file, page)"
        " VALUES (?,?,?,?,?,?,?,?)",
        [(r.kind, r.code, r.description, r.lru, r.task_ref, task_ids.get(r.task_ref), r.file, r.page)
         for r in rows])
    db.execute("""
        INSERT INTO tasks_fts (rowid, title, index_text, description, causes, body)
        SELECT t.id, t.title,
               (SELECT group_concat(i.lru || ' ' || i.code || ' ' || i.description, ' | ')
                  FROM index_entries i WHERE i.task_id = t.id),
               t.description,
               (SELECT group_concat(value, ' | ') FROM json_each(t.possible_causes)),
               t.body
          FROM tasks t""")
    db.executemany(
        "INSERT INTO aircraft VALUES (:effectivity, :model, :operator, :block_number, :serial,"
        " :line_number, :registration)", aircraft)
    db.commit()
    db.close()
    tmp.replace(db_out)

    report = build_report(chapters, rows, cabin_unparsed, aircraft, task_ids, time.time() - t0)
    (out_dir / "parse_report.md").write_text(report, encoding="utf-8")
    tasks = [t for ch in chapters for t in ch.tasks]
    kinds = Counter(r.kind for r in rows)
    return {"tasks": len(tasks), "fault_codes": kinds["fault_code"], "maint_msgs": kinds["maint_msg"],
            "cabin_codes": kinds["cabin_fault_code"], "aircraft": len(aircraft),
            "unindexed_tasks": len([t for t in tasks if t.ref not in {r.task_ref for r in rows}])}


def main() -> None:
    """Rebuild the database of the active edition."""
    from . import editions
    ed = editions.active_edition()
    if not ed:
        raise SystemExit("还没有导入任何手册")
    stats = build(ed["manual_dir"], editions.data_dir(ed["key"]))
    print(f"done -> {editions.db_path(ed['key'])}  stats: {stats}")


def build_report(chapters, rows, cabin_unparsed, aircraft, task_ids, elapsed) -> str:
    tasks = [t for ch in chapters for t in ch.tasks]
    kinds = Counter(r.kind for r in rows)
    dangling = [r for r in rows if r.task_ref not in ("AIRLINE METHOD", NO_REFERENCE) and r.task_ref not in task_ids]
    warn = [t for t in tasks if t.warnings]
    no_causes = [t for t in tasks if t.kind == "fault_isolation" and not t.possible_causes]
    unparsed = [(ch.file, u) for ch in chapters for u in ch.unparsed] + [("FM front matter", u) for u in cabin_unparsed]
    referenced = {r.task_ref for r in rows}
    unindexed = [t for t in tasks if t.ref not in referenced]

    out = ["# FIM 解析质量报告", "", f"耗时 {elapsed:.0f} 秒", "", "## 总体统计", "",
           "| 项目 | 数量 |", "|---|---|",
           f"| 章节文件 | {len(chapters)} |",
           f"| 任务总数 | {len(tasks)} |",
           f"| 其中 BITE 任务 | {sum(t.kind == 'bite' for t in tasks)} |",
           f"| 有可能原因（Possible Causes）的排故任务 | {sum(bool(t.possible_causes) for t in tasks)} |",
           f"| 有跳开关表的任务 | {sum(bool(t.circuit_breakers) for t in tasks)} |",
           f"| 引用 AMM 任务的任务 | {sum(bool(t.amm_refs) for t in tasks)} |",
           f"| 故障代码（章节索引） | {kinds['fault_code']} |",
           f"| 维护信息 | {kinds['maint_msg']} |",
           f"| 客舱故障代码 | {kinds['cabin_fault_code']} |",
           f"| 有效飞机 | {len(aircraft)} |", "",
           "## 有效飞机", "", "| 有效性代码 | 机型 | 注册号 | 序列号 | 线号 |", "|---|---|---|---|---|"]
    out += [f"| {a['effectivity']} | {a['model']} | {a['registration']} | {a['serial']} | {a['line_number']} |"
            for a in aircraft]
    out += ["", "## 各章统计", "", "| 文件 | 任务 | 故障代码 | 维护信息 |", "|---|---|---|---|"]
    for ch in chapters:
        c = Counter(r.kind for r in ch.index_rows)
        out.append(f"| {ch.file} | {len(ch.tasks)} | {c['fault_code']} | {c['maint_msg']} |")

    def section(title, items, fmt, limit=60):
        out.extend(["", f"## {title}（{len(items)}）", ""])
        out.extend(f"- {fmt(i)}" for i in items[:limit])
        if len(items) > limit:
            out.append(f"- ……其余 {len(items) - limit} 条省略")

    section("无 Description/General 段的任务（手册原文如此，非解析错误）", warn, lambda t: f"{t.ref} ({t.file} p{t.start_page}): {', '.join(t.warnings)}")
    section("索引指向但未找到的任务", dangling, lambda r: f"[{r.kind}] {r.code or r.lru} {r.description[:60]} -> {r.task_ref} ({r.file} p{r.page})")
    section("索引中无法解析的行", unparsed, lambda u: f"{u[0]} {u[1][:160]}")
    section("没有 Possible Causes 的排故任务", no_causes, lambda t: f"{t.ref} {t.title[:80]} ({t.file} p{t.start_page})", 30)
    section("没有任何索引指向的任务（只能靠全文检索找到）", unindexed, lambda t: f"{t.ref} {t.title[:80]}", 30)
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    main()
