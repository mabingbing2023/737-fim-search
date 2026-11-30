"""Local web app: uv run python -m fim_search.server [--port 7370] [--no-browser]."""
import argparse
import json
import re
import socket
import threading
import urllib.request
import webbrowser
from dataclasses import asdict
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import editions, userdata
from .glossary import Glossary
from .search import Match, Searcher
from .translate import Translator

WEB_DIR = Path(__file__).parent / "web"
DEFAULT_PORT = 7370
PORT_ATTEMPTS = 10
SECTION_LABELS = {
    "description": "描述 Description", "general": "概述 General", "possible_causes": "可能原因 Possible Causes",
    "circuit_breakers": "跳开关 Circuit Breakers", "related_data": "相关资料 Related Data",
    "initial_evaluation": "初步评估 Initial Evaluation", "procedure": "排故程序 Fault Isolation Procedure",
    "repair_confirmation": "修复确认 Repair Confirmation",
}
STAGE_LABELS = {"copying": "复制手册文件", "parsing": "解析手册", "embedding": "生成语义向量"}


class State:
    """Shared search state. SQLite access and glossary reloads are serialised with a lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.edition_key = None
        self.searcher = None
        self._feedback_mtime = None
        self.reload_glossary()
        self.reset_searcher()

    def reset_searcher(self) -> None:
        """(Re)load the searcher for the active edition; None when there is no ready edition."""
        ed = editions.active_edition()
        key = ed["key"] if ed and ed["status"] == "ready" else None
        if key == self.edition_key and (self.searcher is not None) == (key is not None):
            return  # nothing changed
        self.searcher = None
        self.edition_key = None
        if key:
            try:
                self.searcher = Searcher()
                self.searcher.glossary = Glossary()
                self.searcher.zh_titles = self.titles
                self.searcher.set_feedback(userdata.load_feedback())
                self._feedback_mtime = (userdata.FEEDBACK_PATH.stat().st_mtime
                                        if userdata.FEEDBACK_PATH.exists() else None)
                self.edition_key = key
            except RuntimeError:
                pass

    def refresh_feedback(self) -> None:
        """Reload feedback.csv into the searcher when it changed on disk."""
        path = userdata.FEEDBACK_PATH
        mtime = path.stat().st_mtime if path.exists() else None
        if mtime != self._feedback_mtime:
            self._feedback_mtime = mtime
            entries = userdata.load_feedback()
            if self.searcher is not None:
                self.searcher.set_feedback(entries)

    def reload_glossary(self) -> None:
        self.translator = Translator()
        self.titles = userdata.load_titles()
        if self.searcher is not None:
            self.searcher.glossary = Glossary()
            self.searcher.zh_titles = self.titles

    def title_zh(self, ref: str, title: str) -> tuple[str, bool]:
        """(Chinese title, proofread?)"""
        if ref in self.titles:
            return self.titles[ref], True
        return self.translator.translate(title.removesuffix(" - Fault Isolation")), False


state: State | None = None
imports: dict[str, dict] = {}  # key -> {stage, fraction, error}; in-memory build progress
app = FastAPI(title="737 FIM 排故程序检索")


def get_state() -> State:
    global state
    if state is None:
        state = State()
    return state


def require_searcher(s: State) -> Searcher:
    s.reset_searcher()
    if s.searcher is None:
        raise HTTPException(503, "还没有可用的手册，请先在“手册”里导入现行有效的 FIM 手册")
    return s.searcher


class TitleIn(BaseModel):
    title_zh: str


class TermIn(BaseModel):
    zh: str
    en: str
    category: str = "component"


class FeedbackIn(BaseModel):
    query: str
    ref: str


class PathIn(BaseModel):
    path: str


@app.get("/api/aircraft")
def aircraft():
    s = get_state()
    with s.lock:
        searcher = require_searcher(s)
        return [dict(r) for r in searcher.db.execute(
            "SELECT effectivity, registration, model, serial, line_number FROM aircraft ORDER BY effectivity")]


@app.get("/api/search")
def search(q: str, aircraft: str | None = None, limit: int = 20):
    s = get_state()
    with s.lock:
        searcher = require_searcher(s)
        s.refresh_feedback()
        try:
            result = searcher.search(q, aircraft=aircraft or None, limit=min(limit, 100))
        except ValueError as e:
            raise HTTPException(400, str(e))
        hits = []
        frm = searcher.frm_matches(q)
        by_task = {}
        for m in frm:
            if m["task_id"] is not None:
                by_task.setdefault(m["task_id"], m)
        for h in result.hits:
            zh, proofread = s.title_zh(h.ref, h.title)
            if h.task_id in by_task:
                m = by_task[h.task_id]
                h.matches.insert(0, Match("frm", f"机组报告: {m['description'][:90]}（{m['code']}）"))
            hits.append(asdict(h) | {"title_zh": zh, "title_zh_proofread": proofread})
    return {"query": q, "detected": [asdict(m) for m in result.detected],
            "groups": [asdict(g) for g in result.groups], "unknown": result.unknown,
            "crew_reports": [{k: m[k] for k in ("description", "code", "ref")} for m in frm],
            "no_task": [asdict(m) for m in result.airline_method], "hidden": result.hidden, "hits": hits}


@app.get("/api/tasks/{ref}")
def task(ref: str):
    s = get_state()
    with s.lock:
        searcher = require_searcher(s)
        row = searcher.db.execute("SELECT * FROM tasks WHERE ref = ?", (ref,)).fetchone()
        if not row:
            raise HTTPException(404, f"no task {ref}")
        entries = [dict(r) for r in searcher.db.execute(
            "SELECT kind, code, lru, description FROM index_entries WHERE task_id = ? ORDER BY kind, code",
            (row["id"],))]
        amm_refs = resolve_amm_refs(json.loads(row["amm_refs"]))
        doc_refs = resolve_doc_refs(json.loads(row["doc_refs"]))
        for r in amm_refs:
            if r.get("title"):
                zh = s.translator.translate(r["title"])
                if zh != r["title"]:
                    r["title_zh"] = zh
        for r in doc_refs:
            if r.get("title"):
                zh = s.translator.translate(r["title"])
                if zh != r["title"]:
                    r["title_zh"] = zh
        fim_refs = json.loads(row["fim_refs"])
        linked = {r["ref"]: r["title"] for r in searcher.db.execute(
            f"SELECT ref, title FROM tasks WHERE ref IN ({','.join('?' * len(fim_refs))})", fim_refs)}
        zh, proofread = s.title_zh(row["ref"], row["title"])
        sections = json.loads(row["sections"])
        return {
            "ref": row["ref"], "task_code": row["task_code"], "kind": row["kind"], "title": row["title"],
            "title_zh": zh, "title_zh_proofread": proofread, "file": row["file"],
            "start_page": row["start_page"], "end_page": row["end_page"],
            "effectivity": json.loads(row["effectivity"]),
            "possible_causes": [{"en": c, "zh": s.translator.translate(c)} for c in json.loads(row["possible_causes"])],
            "circuit_breakers": json.loads(row["circuit_breakers"]),
            "amm_refs": amm_refs,
            "fim_refs": [{"ref": r, "title": linked.get(r)} for r in fim_refs],
            "doc_refs": doc_refs,
            "index_entries": entries,
            "sections": [{"key": k, "label": SECTION_LABELS.get(k, k), "text": sections[k]}
                         for k in SECTION_LABELS if k in sections],
        }


@app.put("/api/tasks/{ref}/title_zh")
def set_title(ref: str, body: TitleIn):
    s = get_state()
    with s.lock:
        searcher = require_searcher(s)
        if not searcher.db.execute("SELECT 1 FROM tasks WHERE ref = ?", (ref,)).fetchone():
            raise HTTPException(404, f"no task {ref}")
        s.titles = userdata.save_title(ref, body.title_zh)
        if s.searcher is not None:
            s.searcher.zh_titles = s.titles
        return {"ref": ref, "title_zh": s.titles.get(ref, "")}


STOPWORDS_EN = {"a", "an", "the", "is", "are", "of", "to", "and", "or", "in", "on", "for", "with",
                "not", "no", "-", "fault", "isolation", "procedure"}


_stats_cache: dict = {}


@app.delete("/api/feedback")
def delete_feedback(query: str):
    removed = userdata.remove_feedback(query)
    if not removed:
        raise HTTPException(404, "没有找到这条记录")
    with get_state().lock:
        s = get_state()
        s._feedback_mtime = None  # force reload so the boost stops immediately
        s.refresh_feedback()
    return {"removed": removed}


@app.get("/api/feedback_stats")
def feedback_stats():
    """Accumulated feedback count plus a replay evaluation: would each confirmed answer rank top1/3/10 now?"""
    s = get_state()
    with s.lock:
        searcher = require_searcher(s)
        s.refresh_feedback()
        path = userdata.FEEDBACK_PATH
        mtime = path.stat().st_mtime if path.exists() else 0
        if _stats_cache.get("mtime") == mtime:
            return _stats_cache["data"]
        rows = []
        if path.exists():
            import csv as csv_mod
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv_mod.DictReader(f))
        entries, per_query = [], {}
        for r in rows:
            q, ref = (r.get("query") or "").strip(), (r.get("expected") or "").strip()
            if q and ref:
                per_query[q] = (ref, r.get("time", ""))  # latest confirmation per query wins
        found = {1: 0, 3: 0, 10: 0}
        for q, (ref, time) in per_query.items():
            result = searcher.search(q, limit=10)
            rank = next((i + 1 for i, h in enumerate(result.hits) if h.ref == ref), None)
            for k in found:
                found[k] += bool(rank and rank <= k)
            entries.append({"query": q, "ref": ref, "time": time, "rank": rank})
        total = len(per_query)
        data = {"total": total,
                "top1": round(found[1] / total, 3) if total else None,
                "top3": round(found[3] / total, 3) if total else None,
                "top10": round(found[10] / total, 3) if total else None,
                "entries": sorted(entries, key=lambda e: e["time"], reverse=True)[:30]}
        _stats_cache.clear()
        _stats_cache.update({"mtime": mtime, "data": data})
        return data


@app.get("/api/suggest_term")
def suggest_term(zh: str, q: str = ""):
    """Suggest manual English wordings for an unknown Chinese term, mined from the top vector hits."""
    s = get_state()
    with s.lock:
        searcher = require_searcher(s)
        if not searcher.vectors:
            return {"candidates": []}
        embedder, matrix, task_ids = searcher.vectors
        import numpy as np
        sims = matrix @ embedder.embed_query(q or zh)
        top_ids, seen = [], set()
        for i in sims.argsort()[::-1][:120]:
            tid = int(task_ids[i])
            if tid >= 0 and tid not in seen:
                seen.add(tid)
                top_ids.append(tid)
            if len(top_ids) >= 6:
                break
        if not top_ids:
            return {"candidates": []}
        rows = list(searcher.db.execute(
            f"SELECT ref, title FROM tasks WHERE id IN ({','.join('?' * len(top_ids))})", top_ids))
        # mine n-grams (1-3 words) plus the cleaned full title from each hit
        phrases = {}  # lowercased phrase -> (display, source ref)
        word_re = re.compile(r"[A-Za-z][A-Za-z0-9/#.]*")
        for row in rows:
            title = re.sub(r"\s*-\s*Fault Isolation\s*$", "", row["title"], flags=re.I).strip()
            words = word_re.findall(title)
            if title and len(title) <= 60:
                phrases.setdefault(title.lower(), (title, row["ref"]))
            for n in (1, 2, 3):
                for start in range(len(words) - n + 1):
                    gram = words[start:start + n]
                    if gram[0].lower() in STOPWORDS_EN or gram[-1].lower() in STOPWORDS_EN:
                        continue
                    if all(w.lower() in STOPWORDS_EN for w in gram):
                        continue
                    text = " ".join(gram)
                    key = text.lower()
                    if len(key) < 3 or key in phrases:
                        continue
                    phrases[key] = (text, row["ref"])
        if not phrases:
            return {"candidates": []}
        keys = list(phrases)
        vecs = embedder.embed_passages(keys)
        zh_vec = embedder.embed_query(zh)
        order = sorted(range(len(keys)), key=lambda i: -(vecs[i] @ zh_vec))
        candidates = [{"en": phrases[keys[i]][0], "ref": phrases[keys[i]][1],
                       "sim": round(float(vecs[i] @ zh_vec), 3)} for i in order[:8]]
        return {"candidates": candidates}


@app.post("/api/glossary")
def add_term(body: TermIn):
    s = get_state()
    try:
        userdata.add_glossary_term(body.zh, body.en, body.category)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with s.lock:
        s.reload_glossary()
    return {"ok": True}


@app.post("/api/feedback")
def feedback(body: FeedbackIn):
    userdata.add_feedback(body.query, body.ref)
    return {"ok": True}


def resolve_amm_refs(refs: list[str]) -> list[dict]:
    """Attach jump links to AMM references when an AMM edition is active."""
    idx, ed = amm_index()
    out = []
    for number in refs:
        hit = idx.get(number)
        if hit is None:
            candidates = [t for t in idx if t.startswith(number) or number.startswith(t)]
            hit = idx[sorted(candidates)[0]] if candidates else None
        out.append({"number": number,
                    **({"title": hit["title"], "url": f"/pdf/amm/{hit['file']}#page={hit['page']}"} if hit else {})})
    return out


# ---------- manual edition management ----------

def edition_view(ed: dict, active: dict) -> dict:
    view = {k: ed[k] for k in ("key", "identifier", "customized_for", "issue_level", "issued",
                               "title", "applicability", "status", "error", "imported_at", "stats")}
    view["manual_type"] = ed.get("manual_type", "fim")
    view["active"] = active.get(view["manual_type"]) == ed["key"]
    view["import"] = imports.get(ed["key"])
    if ed["status"] == "ready" and view["manual_type"] == "fim":
        view["titles"] = editions.title_carryover(ed["key"])
    return view


@app.get("/api/editions")
def list_editions():
    reg = editions.load_registry()
    return {"active": reg["active"], "editions": [edition_view(e, reg["active"]) for e in reg["editions"]]}


@app.get("/api/editions/candidates")
def edition_candidates():
    """Scan Downloads/Desktop one level deep for folders that look like Boeing manual packages."""
    out, seen = [], set()
    for parent in (Path.home() / "Downloads", Path.home() / "Desktop"):
        if not parent.is_dir():
            continue
        try:
            children = sorted(parent.iterdir())
        except OSError:
            continue
        for folder in children:
            if not folder.is_dir() or folder.name.startswith(".") or folder in seen:
                continue
            seen.add(folder)
            if not (folder / "index.html").is_file():
                continue
            try:
                meta = editions.inspect_folder(str(folder))
                existing = editions.get_edition(meta["key"])
                out.append({"path": str(folder), "title": meta["title"], "manual_type": meta["manual_type"],
                            "label": f"{meta['customized_for']} 第{meta['issue_level']}版",
                            "identifier": meta["identifier"], "imported": bool(existing)})
            except ValueError:
                continue  # has index.html but is not a manual package
    return {"candidates": out}


@app.post("/api/editions/inspect")
def inspect(body: PathIn):
    try:
        meta = editions.inspect_folder(body.path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    active = editions.active_edition(meta["manual_type"])
    warnings = []
    existing = editions.get_edition(meta["key"])
    if existing:
        warnings.append("这个版本已经导入过，重新导入会覆盖它")
    if active and meta["issued"] and active["issued"] and meta["issued"] < active["issued"]:
        warnings.append(f"注意：这个版本（{meta['issued'][:10]}）比现行版本（{active['issued'][:10]}）更旧")
    return meta | {"warnings": warnings}


@app.post("/api/editions/import")
def import_edition(body: PathIn):
    try:
        meta = editions.inspect_folder(body.path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    key = meta["key"]
    if key in imports and imports[key].get("stage") not in (None, "done", "failed"):
        raise HTTPException(409, "这个版本正在导入中")

    def run():
        def progress(stage, fraction):
            imports[key] = {"stage": stage, "fraction": round(fraction, 3)}
        try:
            record = editions.run_import(body.path, progress)
            imports[key] = {"stage": "done", "fraction": 1.0, "stats": record.get("stats", {})}
        except Exception as e:
            imports[key] = {"stage": "failed", "fraction": 0.0, "error": str(e)}
        finally:
            with get_state().lock:
                s = get_state()
                s.edition_key = None  # force reload on next request
                s.reset_searcher()

    imports[key] = {"stage": "copying", "fraction": 0.0}
    threading.Thread(target=run, daemon=True).start()
    return {"key": key, "started": True}


@app.post("/api/editions/{key}/activate")
def activate_edition(key: str):
    try:
        ed = editions.activate(key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with get_state().lock:
        s = get_state()
        s.edition_key = None
        s.reset_searcher()
    return {"active": ed["key"]}


@app.delete("/api/editions/{key}")
def delete_edition(key: str):
    if key in imports and imports[key].get("stage") not in (None, "done", "failed"):
        raise HTTPException(409, "该版本正在导入中，不能删除")
    try:
        editions.delete_edition(key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


_diagram_indexes: dict[str, dict] = {}


def diagram_index(manual_type: str) -> tuple[dict, dict | None]:
    """(figure index, active ssm/wdm edition), cached per edition key."""
    ed = editions.active_edition(manual_type)
    if not ed or ed["status"] != "ready":
        return {}, None
    cache_key = f"{manual_type}:{ed['key']}"
    if cache_key not in _diagram_indexes:
        from .diagram_index import load_index
        for k in [k for k in _diagram_indexes if k.startswith(manual_type + ":")]:
            del _diagram_indexes[k]
        _diagram_indexes[cache_key] = load_index(editions.data_dir(ed["key"]))
    return _diagram_indexes[cache_key], ed


def resolve_doc_refs(refs: list[str]) -> list[dict]:
    """Attach jump links to SSM/WDM figure references."""
    out = []
    for ref in refs:
        m = re.match(r"(SSM|WDM)\s+(\d{2}-\d{2}-\d{2})$", ref)
        entry = {"ref": ref}
        if m:
            idx, ed = diagram_index(m.group(1).lower())
            hit = idx.get(m.group(2))
            if hit:
                entry["title"] = hit["title"]
                entry["url"] = f"/pdf/{m.group(1).lower()}/{hit['file']}#page={hit['page']}"
        out.append(entry)
    return out


_amm_indexes: dict[str, dict] = {}


def amm_index() -> tuple[dict, dict | None]:
    """(task index, active amm edition), cached per edition key."""
    ed = editions.active_edition("amm")
    if not ed or ed["status"] != "ready":
        return {}, None
    if ed["key"] not in _amm_indexes:
        from .amm_index import load_index
        _amm_indexes.clear()  # only one edition is active at a time; do not pile up indexes
        _amm_indexes[ed["key"]] = load_index(editions.data_dir(ed["key"]))
    return _amm_indexes[ed["key"]], ed


@app.get("/api/amm_tasks/{number}")
def amm_task(number: str):
    idx, ed = amm_index()
    if ed is None:
        raise HTTPException(404, "还没有导入 AMM 手册")
    hit = idx.get(number)
    if hit is None:
        candidates = [t for t in idx if t.startswith(number) or number.startswith(t)]
        if candidates:
            hit = idx[sorted(candidates)[0]]
    if hit is None:
        raise HTTPException(404, f"AMM 里找不到任务 {number}")
    return {"task": number, **hit, "url": f"/pdf/amm/{hit['file']}#page={hit['page']}"}


@app.get("/pdf/amm/{name}")
def pdf_amm(name: str):
    return serve_pdf("amm", name)


@app.get("/pdf/ssm/{name}")
def pdf_ssm(name: str):
    return serve_pdf("ssm", name)


@app.get("/pdf/wdm/{name}")
def pdf_wdm(name: str):
    return serve_pdf("wdm", name)


@app.get("/pdf/{name}")
def pdf(name: str):
    return serve_pdf("fim", name)


def serve_pdf(manual_type: str, name: str):
    ed = editions.active_edition(manual_type)
    if not ed:
        raise HTTPException(404)
    manual_dir = Path(ed["manual_dir"])
    path = manual_dir / name
    # Only serve PDF files that sit directly in the manual folder.
    if path.parent != manual_dir or path.suffix.upper() != ".PDF" or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf")


class NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        res = await super().get_response(path, scope)
        res.headers["cache-control"] = "no-cache"
        return res


app.mount("/", NoCacheStaticFiles(directory=WEB_DIR, html=True), name="web")


def main() -> None:
    parser = argparse.ArgumentParser(description="启动 737 FIM 排故检索网页")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    open_browser = (lambda u: webbrowser.open(u)) if not args.no_browser else (lambda u: None)
    for port in range(args.port, args.port + PORT_ATTEMPTS):
        url = f"http://{args.host}:{port}"
        if _is_our_server(url):
            print(f"排故检索已经在运行：{url}，直接打开浏览器。")
            open_browser(url)
            return
        if _port_free(args.host, port):
            break
        print(f"端口 {port} 被其他程序占用，尝试下一个端口……")
    else:
        raise SystemExit(f"端口 {args.port}-{args.port + PORT_ATTEMPTS - 1} 都被占用，请用 --port 指定其他端口")
    print("正在加载数据和模型……")
    userdata.commit_changes("启动时快照（含手动编辑）")
    editions.cleanup_interrupted()
    get_state()
    config = uvicorn.Config(app, host=args.host, port=port, log_level="warning")
    server = uvicorn.Server(config)

    def announce():
        while not server.started:
            threading.Event().wait(0.1)
        print(f"已就绪：{url}（关闭此窗口即停止服务）")
        open_browser(url)

    threading.Thread(target=announce, daemon=True).start()
    server.run()


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def _is_our_server(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/api/editions", timeout=1) as res:
            return res.status == 200 and isinstance(json.load(res), dict)
    except (OSError, ValueError):
        return False


if __name__ == "__main__":
    main()
