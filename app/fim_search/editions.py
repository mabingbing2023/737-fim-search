"""Manual edition registry: import, validate, activate and build FIM manual editions.

Layout:
  data/editions.json            registry (active key + edition records)
  data/editions/<key>/          generated data per edition: fim.db, vectors_*.npz, parse_report.md
  manuals_store/<key>/          managed copy of the manual PDFs (unless the edition is a referenced folder)
"""
import json
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import APP_DIR, DATA_DIR

STORE_DIR = APP_DIR / "manuals_store"
REGISTRY_PATH = DATA_DIR / "editions.json"
LEGACY_MANUAL = APP_DIR.parent / "客户化手册" / "JOY_FIM__D633A103-JOY__PDF_20250215T080000Z"
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_registry() -> dict:
    bootstrap()
    reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    if not isinstance(reg.get("active"), dict):  # pre-multi-type registry
        reg["active"] = {"fim": reg["active"]} if reg.get("active") else {}
        for e in reg["editions"]:
            e.setdefault("manual_type", "fim")
        save_registry(reg)
    return reg


def save_registry(reg: dict) -> None:
    with _lock:
        REGISTRY_PATH.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")


def bootstrap() -> None:
    """First run after the multi-edition upgrade: adopt the legacy single-manual data, if present."""
    with _lock:
        if REGISTRY_PATH.exists():
            return
        legacy_db = DATA_DIR / "fim.db"
        if not (legacy_db.exists() and LEGACY_MANUAL.is_dir()):
            save_registry_unlocked({"active": {}, "editions": []})
            return
        meta = read_manual_meta(LEGACY_MANUAL)
        meta["manual_type"] = "fim"
        key = edition_key(meta)
        data_dir = DATA_DIR / "editions" / key
        data_dir.mkdir(parents=True, exist_ok=True)
        for name in ("fim.db", "parse_report.md", "vectors_bge-m3.npz"):
            src = DATA_DIR / name
            if src.exists():
                shutil.move(str(src), data_dir / name)
        manual_dir = STORE_DIR / key
        if not manual_dir.exists():
            STORE_DIR.mkdir(exist_ok=True)
            shutil.copytree(LEGACY_MANUAL, manual_dir)
        record = make_record(meta, key, manual_dir, managed=True)
        record["stats"] = db_stats(data_dir(key) / "fim.db")
        reg = {"active": {"fim": key}, "editions": [record]}
        REGISTRY_PATH.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")


def db_stats(path) -> dict:
    """Summary counts from an existing fim.db (empty dict when unavailable)."""
    import sqlite3
    from collections import Counter
    if not Path(path).exists():
        return {}
    try:
        db = sqlite3.connect(path)
        kinds = Counter(r[0] for r in db.execute("SELECT kind FROM index_entries"))
        tasks = db.execute("SELECT count(*) FROM tasks").fetchone()[0]
        unindexed = db.execute("SELECT count(*) FROM tasks t WHERE NOT EXISTS"
                               " (SELECT 1 FROM index_entries i WHERE i.task_ref = t.ref)").fetchone()[0]
        aircraft = db.execute("SELECT count(*) FROM aircraft").fetchone()[0]
        db.close()
        return {"tasks": tasks, "fault_codes": kinds["fault_code"], "maint_msgs": kinds["maint_msg"],
                "cabin_codes": kinds["cabin_fault_code"], "aircraft": aircraft, "unindexed_tasks": unindexed}
    except sqlite3.Error:
        return {}


def cleanup_interrupted() -> None:
    """A server restart kills any in-progress build; mark those editions as failed so they can be re-imported."""
    reg = load_registry()
    changed = False
    for e in reg["editions"]:
        if e["status"] in ("copying", "parsing", "embedding"):
            e["status"] = "failed"
            e["error"] = "导入过程中服务被停止，请重新导入"
            changed = True
    if changed:
        save_registry(reg)


def save_registry_unlocked(reg: dict) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")


def make_record(meta: dict, key: str, manual_dir: Path, managed: bool) -> dict:
    return {
        "key": key, "manual_type": meta.get("manual_type", "fim"),
        "identifier": meta.get("identifier", ""), "customized_for": meta.get("customized_for", ""),
        "issue_level": meta.get("issue_level", ""), "issued": meta.get("issued", ""), "title": meta.get("title", ""),
        "applicability": meta.get("applicability", ""), "airplane_range": meta.get("airplane_range", []),
        "manual_dir": str(manual_dir), "managed": managed, "status": "ready", "error": None,
        "imported_at": _now(), "stats": {},
    }


def read_manual_meta(folder: Path) -> dict:
    """Extract identity metadata from the PTP package index.html (JSON-LD)."""
    index = folder / "index.html"
    if not index.exists():
        raise ValueError("文件夹里没有 index.html，不是波音 PTP 手册包")
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>',
                  index.read_text(encoding="utf-8", errors="replace"), re.S)
    if not m:
        raise ValueError("index.html 里没有 JSON-LD 元数据")
    ld = json.loads(m.group(1))
    return {
        "identifier": ld.get("identifier", ""), "customized_for": ld.get("customizedFor", ""),
        "issue_level": str(ld.get("issueLevel", "")), "issued": ld.get("issued", ""),
        "title": ld.get("title", ""), "volume": ld.get("volumeTitle", "") or "",
        "applicability": ld.get("applicabilityLabel", ""),
        "airplane_range": ld.get("applicableAirplaneRange", []),
    }


MANUAL_TYPE_LABELS = {"fim": "故障隔离手册 FIM", "amm": "维护手册 AMM",
                      "ssm": "系统原理图 SSM", "wdm": "线路图 WDM", "frm": "故障报告手册 FRM"}


def manual_type(meta: dict) -> str | None:
    """Classify a PTP package; None when it is a manual this app does not handle."""
    title = meta["title"].upper()
    if "Fault Isolation" in meta["title"]:
        return "fim"
    if "Aircraft Maintenance Manual" in meta["title"] and meta.get("volume") == "Aircraft Maintenance Manual":
        return "amm"
    if "FAULT REPORTING MANUAL" in title:
        return "frm"
    if "SYSTEM SCHEMATIC MANUAL" in title:
        return "ssm"
    if "WIRING DIAGRAM MANUAL" in title:
        return "wdm"
    return None


def validate_manual(folder: Path, mtype: str = "fim") -> list[str]:
    """Structural checks beyond metadata; returns a list of problems (empty means OK)."""
    problems = []
    pdfs = list(folder.glob("*.PDF"))
    if mtype == "fim":
        if len(pdfs) < 10:
            problems.append(f"只找到 {len(pdfs)} 个 PDF 文件，手册包不完整？")
        if not list(folder.glob("FM_*.PDF")):
            problems.append("缺少 FM 前言文件（FM_*.PDF），无法解析机队和客舱故障代码")
    elif not pdfs:
        problems.append("文件夹里没有 PDF 文件")
    return problems


def inspect_folder(path: str) -> dict:
    """Validate a folder the user wants to import; raises ValueError with a Chinese message."""
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"文件夹不存在：{folder}")
    meta = read_manual_meta(folder)
    mtype = manual_type(meta)
    if mtype is None:
        what = meta["title"] or "未知手册"
        if meta.get("volume"):
            what += f"（{meta['volume']}）"
        raise ValueError(f"这是《{what}》，目前只支持导入 FIM、AMM（程序分册）、SSM、WDM、FRM")
    meta["manual_type"] = mtype
    problems = validate_manual(folder, mtype)
    if problems:
        raise ValueError("；".join(problems))
    if not meta["identifier"] or not meta["issue_level"]:
        raise ValueError("元数据缺少手册编号或修订版本号")
    return meta | {"folder": str(folder), "key": edition_key(meta)}


def edition_key(meta: dict) -> str:
    return f"{meta['identifier']}@{meta['issue_level']}"


def get_edition(key: str) -> dict | None:
    return next((e for e in load_registry()["editions"] if e["key"] == key), None)


def active_edition(manual_type_: str = "fim") -> dict | None:
    reg = load_registry()
    key = reg["active"].get(manual_type_)
    return next((e for e in reg["editions"] if e["key"] == key), None)


def data_dir(key: str) -> Path:
    return DATA_DIR / "editions" / key


def db_path(key: str) -> Path:
    return data_dir(key) / "fim.db"


def active_db_path() -> Path | None:
    ed = active_edition("fim")
    return db_path(ed["key"]) if ed else None


def activate(key: str) -> dict:
    reg = load_registry()
    ed = next((e for e in reg["editions"] if e["key"] == key), None)
    if not ed:
        raise ValueError(f"没有版本 {key}")
    if ed["status"] != "ready":
        raise ValueError("该版本还未就绪，不能设为现行")
    reg["active"][ed.get("manual_type", "fim")] = key
    save_registry(reg)
    return ed


def delete_edition(key: str) -> None:
    reg = load_registry()
    ed = next((e for e in reg["editions"] if e["key"] == key), None)
    if not ed:
        raise ValueError(f"没有版本 {key}")
    if key in reg["active"].values():
        raise ValueError("不能删除现行版本，请先切换到其他版本")
    reg["editions"] = [e for e in reg["editions"] if e["key"] != key]
    save_registry(reg)
    shutil.rmtree(data_dir(key), ignore_errors=True)
    if ed.get("managed"):
        shutil.rmtree(ed["manual_dir"], ignore_errors=True)


def run_import(folder: str, progress) -> dict:
    """Copy the manual into the store, parse it and build vectors. `progress(stage, fraction)` is called along the way."""
    meta = inspect_folder(folder)
    key = meta["key"]
    reg = load_registry()
    reg["editions"] = [e for e in reg["editions"] if e["key"] != key]  # re-import replaces
    record = make_record(meta, key, STORE_DIR / key, managed=True)
    record["status"] = "copying"
    reg["editions"].append(record)
    save_registry(reg)
    try:
        src, dst = Path(meta["folder"]), STORE_DIR / key
        progress("copying", 0.0)
        if src != dst.resolve():
            shutil.rmtree(dst, ignore_errors=True)
            STORE_DIR.mkdir(exist_ok=True)
            shutil.copytree(src, dst)
        record["manual_dir"] = str(dst)
        out = data_dir(key)
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True, exist_ok=True)

        t0 = time.time()
        if meta["manual_type"] == "amm":
            from .amm_index import build_amm_index
            progress("parsing", 0.0)
            record["stats"] = build_amm_index(dst, out) | {"parse_seconds": round(time.time() - t0)}
        elif meta["manual_type"] in ("ssm", "wdm"):
            from .diagram_index import build_diagram_index
            progress("parsing", 0.0)
            record["stats"] = build_diagram_index(dst, out) | {"parse_seconds": round(time.time() - t0)}
        elif meta["manual_type"] == "frm":
            from .frm_parser import build_frm_index
            progress("parsing", 0.0)
            record["stats"] = build_frm_index(dst, out)
            progress("embedding", 0.0)
            build_frm_vectors(out, lambda done, total: progress("embedding", done / max(total, 1)))
        else:
            from . import build_db, build_vectors
            progress("parsing", 0.0)
            stats = build_db.build(dst, out)
            record["stats"] = stats | {"parse_seconds": round(time.time() - t0)}
            progress("embedding", 0.0)
            build_vectors.build(db_path(key), out / f"vectors_{build_vectors.DEFAULT_MODEL}.npz",
                                lambda done, total: progress("embedding", done / max(total, 1)))
        record["status"] = "ready"
        record["error"] = None
    except Exception as exc:  # keep the failure visible in the UI
        record["status"] = "failed"
        record["error"] = str(exc)
        _update_record(record)
        raise
    _update_record(record)
    reg = load_registry()
    mtype = record.get("manual_type", "fim")
    current = reg["active"].get(mtype)
    if not current or not any(e["key"] == current for e in reg["editions"]):
        reg["active"][mtype] = key
        save_registry(reg)
    return record


def _update_record(record: dict) -> None:
    reg = load_registry()
    reg["editions"] = [record if e["key"] == record["key"] else e for e in reg["editions"]]
    save_registry(reg)


def title_carryover(key: str) -> dict:
    """How the proofread Chinese titles line up with this edition's tasks."""
    import sqlite3
    from .userdata import load_titles
    titles = load_titles()
    if not titles or not db_path(key).exists():
        return {"carried": 0, "missing": 0, "total": len(titles)}
    db = sqlite3.connect(db_path(key))
    refs = {r[0] for r in db.execute("SELECT ref FROM tasks")}
    db.close()
    carried = sum(1 for ref in titles if ref in refs)
    return {"carried": carried, "missing": len(titles) - carried, "total": len(titles)}


def build_frm_vectors(out_dir, progress=None, model: str = "bge-m3") -> None:
    """Embed the FRM entry descriptions so crew-style queries can match them semantically."""
    import numpy as np
    from .embedder import MODELS, Embedder
    from .frm_parser import load_index
    entries = load_index(out_dir)
    if not entries:
        return
    spec = MODELS[model]
    vectors = Embedder(spec).embed_passages([e["description"] for e in entries], progress=progress)
    np.savez_compressed(Path(out_dir) / "vectors_frm.npz", vectors=vectors)
