"use strict";

const $ = (sel) => document.querySelector(sel);
const KIND_LABELS = {
  fault_code: "故障代码", cabin_fault_code: "客舱故障代码", maint_msg: "维护信息",
  fim_task: "FIM 任务号", amm_ref: "引用 AMM", circuit_breaker: "跳开关", text: "全文", semantic: "语义相似", zh_title: "中文标题", frm: "机组报告",
};
const APPLICABILITY = { conditional: "有条件适用", unknown: "有效性未知", not_applicable: "不适用" };
const state = { query: "", hits: [], activeRef: null, tab: "summary" };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
// FTS snippets mark matched words with [ ]; escape first, then turn them into <mark>.
function highlight(s) {
  return esc(s).replace(/\[([^\]]+)\]/g, "<mark>$1</mark>");
}

async function api(path, options = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 2500);
}

function setHash() {
  const p = new URLSearchParams();
  if (state.query) p.set("q", state.query);
  if ($("#aircraft").value) p.set("a", $("#aircraft").value);
  if (state.activeRef) p.set("task", state.activeRef);
  state.hash = "#" + p.toString();
  if (location.hash !== state.hash) history.replaceState(null, "", state.hash);
}

async function applyHash() {
  if (location.hash === state.hash) return;
  const p = new URLSearchParams(location.hash.slice(1));
  $("#aircraft").value = p.get("a") ?? localStorage.getItem("aircraft") ?? "";
  state.activeRef = p.get("task");
  state.query = p.get("q") ?? "";  // keep the task from the URL selected after the search
  $("#q").value = state.query;
  if (p.get("q")) await runSearch();
  if (state.activeRef && !document.querySelector(".hit.active")) openTask(state.activeRef);
}

async function loadAircraft() {
  const list = await api("/api/aircraft");
  const sel = $("#aircraft");
  for (const a of list) {
    sel.insertAdjacentHTML("beforeend",
      `<option value="${esc(a.registration)}">${esc(a.registration)}（${esc(a.model)}，有效性 ${esc(a.effectivity)}）</option>`);
  }
}

async function runSearch() {
  const q = $("#q").value.trim();
  if (!q) return;
  if (q !== state.query) state.activeRef = null;
  state.query = q;
  $("#results").innerHTML = `<div class="loading">检索中……</div>`;
  try {
    const params = new URLSearchParams({ q, limit: 30 });
    if ($("#aircraft").value) params.set("aircraft", $("#aircraft").value);
    const data = await api("/api/search?" + params);
    state.hits = data.hits;
    renderUnderstanding(data);
    renderHits(data);
    if (data.hits.length && !data.hits.some((h) => h.ref === state.activeRef)) openTask(data.hits[0].ref);
  } catch (e) {
    $("#results").innerHTML = `<div class="notice">检索失败：${esc(e.message)}</div>`;
  }
  setHash();
}

function renderUnderstanding(data) {
  const parts = [];
  for (const d of data.detected) parts.push(`<span class="chip code">${esc(KIND_LABELS[d.kind])} ${esc(d.detail)}</span>`);
  for (const g of data.groups) {
    if (g.source.toLowerCase() === g.variants[0]) continue;
    parts.push(`<span class="chip ${g.required ? "" : "optional"}" title="${esc(g.variants.join(" | "))}">${esc(g.source)} → ${esc(g.variants.slice(0, 2).join(" / "))}${g.required ? "" : "（可选）"}</span>`);
  }
  for (const u of data.unknown) {
    parts.push(`<span class="chip unknown">未收录：${esc(u)} <button data-term="${esc(u)}">补充词典</button></span>`);
  }
  for (const r of (data.crew_reports || []).slice(0, 3)) {
    parts.push(`<span class="chip crew" title="FRM 机组故障报告对照${r.ref ? "，对应 " + r.ref : "（FIM 中无直接任务）"}">机组报告: ${esc(r.description.length > 60 ? r.description.slice(0, 60) + "…" : r.description)} → ${esc(r.code)}</span>`);
  }
  const box = $("#understanding");
  box.hidden = !parts.length;
  box.innerHTML = parts.length ? `<span class="label">检索理解：</span>${parts.join("")}` : "";
}

function renderHits(data) {
  const out = [];
  for (const m of data.no_task) out.push(`<div class="notice">${esc(KIND_LABELS[m.kind])} ${esc(m.detail)}：手册中没有对应的 FIM 任务</div>`);
  if (data.hidden) out.push(`<div class="notice">另有 ${data.hidden} 条结果不适用于所选机号，已隐藏。选择“全部机号”可查看。</div>`);
  if (!data.hits.length) out.push(`<div class="placeholder">没有找到匹配的排故程序。可以换一种说法，或在上方把未收录的词补充到词典。</div>`);
  for (const h of data.hits) {
    const badges = [];
    if (h.applicability in APPLICABILITY) badges.push(`<span class="badge ${h.applicability}">${APPLICABILITY[h.applicability]}</span>`);
    if (h.kind === "bite") badges.push(`<span class="badge bite">BITE</span>`);
    const matches = h.matches.slice(0, 2).map((m) =>
      `<li><b>${esc(KIND_LABELS[m.kind] || m.kind)}</b>：${highlight(m.detail)}</li>`).join("");
    out.push(`
      <div class="hit ${h.ref === state.activeRef ? "active" : ""}" data-ref="${esc(h.ref)}">
        <div class="top"><span class="ref copyable" data-copy="${esc(h.ref)}" title="点击复制任务号">${esc(h.ref)}</span>
          <span class="zh">${esc(h.title_zh)}${h.title_zh_proofread ? "" : `<span class="machine" title="由术语词典自动生成，未经人工校对">词典粗译</span>`}</span>
          ${badges.join("")}</div>
        <div class="en">${esc(h.title)}</div>
        <ul class="matches">${matches}</ul>
        <div class="foot"><span>${esc(h.file)} 第 ${h.start_page}–${h.end_page} 页</span>
          <button class="link-btn" data-feedback="${esc(h.ref)}" title="记录为这次查询的正确答案，用于以后评估检索准确率">✓ 这是正确答案</button></div>
      </div>`);
  }
  $("#results").innerHTML = out.join("");
}

async function openTask(ref) {
  state.activeRef = ref;
  document.querySelectorAll(".hit").forEach((el) => el.classList.toggle("active", el.dataset.ref === ref));
  const box = $("#detail");
  box.hidden = false;
  box.innerHTML = `<div class="loading">加载中……</div>`;
  try {
    const t = await api("/api/tasks/" + encodeURIComponent(ref));
    state.task = t;
    renderDetail();
  } catch (e) {
    box.innerHTML = `<div class="notice">加载失败：${esc(e.message)}</div>`;
  }
  setHash();
}

function pdfUrl(t) {
  return `/pdf/${encodeURIComponent(t.file)}#page=${t.start_page}`;
}

function renderDetail() {
  const t = state.task;
  $("#detail").innerHTML = `
    <div class="d-head">
      <span class="ref copyable" data-copy="${esc(t.ref)}" title="点击复制任务号">${esc(t.ref)}</span> <span class="en copyable" data-copy="${esc(t.task_code)}" title="点击复制任务代码">${esc(t.task_code)}</span>
      <h2 id="title-zh">${esc(t.title_zh)}${t.title_zh_proofread ? "" : `<span class="machine">词典粗译</span>`}
        <button class="link-btn" id="edit-title">校对中文标题</button></h2>
      <div class="en">${esc(t.title)}</div>
      <div class="d-meta">
        <span>${esc(t.file)} 第 ${t.start_page}–${t.end_page} 页</span>
        <span>有效性：${esc(t.effectivity.join("；"))}</span>
        <a href="${pdfUrl(t)}" target="_blank">在新窗口打开 PDF ↗</a>
      </div>
      <div class="tabs">
        <button data-tab="summary" class="${state.tab === "summary" ? "on" : ""}">摘要</button>
        <button data-tab="pdf" class="${state.tab === "pdf" ? "on" : ""}">PDF 原文</button>
      </div>
    </div>
    <div class="d-body ${state.tab === "pdf" ? "pdf" : ""}">${state.tab === "pdf" ? `<iframe src="${pdfUrl(t)}"></iframe>` : summaryHtml(t)}</div>`;
}

function summaryHtml(t) {
  const out = [`<p class="note">以下内容由手册自动提取，中文为术语词典注释，仅供定位参考，请以 PDF 原文为准。</p>`];
  if (t.possible_causes.length) {
    out.push(`<h3>可能原因</h3><table><tr><th>#</th><th>手册原文</th><th>术语注释</th></tr>${t.possible_causes.map((c, i) =>
      `<tr><td>${i + 1}</td><td>${esc(c.en)}</td><td>${c.zh === c.en ? "" : esc(c.zh)}</td></tr>`).join("")}</table>`);
  }
  if (t.circuit_breakers.length) {
    out.push(`<h3>跳开关</h3><table><tr><th>面板</th><th>行</th><th>列</th><th>编号</th><th>名称</th></tr>${t.circuit_breakers.map((c) =>
      `<tr><td>${esc(c.panel)}</td><td>${esc(c.row)}</td><td>${esc(c.col)}</td><td>${esc(c.number)}</td><td>${esc(c.name)}</td></tr>`).join("")}</table>`);
  }
  if (t.index_entries.length) {
    out.push(`<h3>指向本任务的故障代码 / 维护信息</h3><table><tr><th>类型</th><th>代码</th><th>描述</th></tr>${t.index_entries.map((e) =>
      `<tr><td>${esc(KIND_LABELS[e.kind])}</td><td>${esc(e.code)}</td><td>${esc([e.lru, e.description].filter(Boolean).join(" "))}</td></tr>`).join("")}</table>`);
  }
  if (t.fim_refs.length) {
    out.push(`<h3>引用的其他 FIM 任务</h3><div class="refs">${t.fim_refs.map((r) =>
      r.title ? `<button data-open="${esc(r.ref)}" title="${esc(r.title)}">${esc(r.ref)}</button>` : `<span>${esc(r.ref)}</span>`).join("")}</div>`);
  }
  if (t.amm_refs.length) {
    out.push(`<h3>引用的 AMM 任务</h3><table><tr><th>任务号</th><th>手册原文标题</th><th>中文粗译</th></tr>${t.amm_refs.map((r) =>
      `<tr><td style="white-space:nowrap">${r.url
        ? `<a class="amm-link" href="${esc(r.url)}" target="_blank" title="点击打开 AMM 对应页">${esc(r.number)}</a>`
        : `<span title="未导入 AMM 或手册中无此任务">${esc(r.number)}</span>`}</td>
        <td>${esc(r.title || "（未找到，可能不适用本机队）")}</td><td>${esc(r.title_zh || "")}</td></tr>`).join("")}</table>`);
  }
  if (t.doc_refs.length) {
    out.push(`<h3>SSM / WDM 图纸</h3><table><tr><th>图号</th><th>手册原文标题</th><th>中文粗译</th></tr>${t.doc_refs.map((r) =>
      `<tr><td style="white-space:nowrap">${r.url
        ? `<a class="amm-link" href="${esc(r.url)}" target="_blank" title="点击打开图纸页">${esc(r.ref)}</a>`
        : `<span title="未导入该图纸手册或手册中无此图">${esc(r.ref)}</span>`}</td>
        <td>${esc(r.title || "（未找到）")}</td><td>${esc(r.title_zh || "")}</td></tr>`).join("")}</table>`);
  }
  out.push(`<h3>手册正文</h3>`);
  for (const s of t.sections) {
    const open = ["description", "general", "initial_evaluation"].includes(s.key) ? "open" : "";
    out.push(`<details ${open}><summary>${esc(s.label)}</summary><pre>${esc(s.text)}</pre></details>`);
  }
  return out.join("");
}

async function editTitle() {
  const t = state.task;
  const h2 = $("#title-zh");
  h2.outerHTML = `<div class="title-edit"><input id="title-input" value="${esc(t.title_zh)}" placeholder="留空则恢复词典粗译">
    <button class="link-btn" id="title-save">保存</button><button class="link-btn" id="title-cancel">取消</button></div>`;
  $("#title-input").focus();
}

async function saveTitle() {
  const t = state.task;
  try {
    await api(`/api/tasks/${encodeURIComponent(t.ref)}/title_zh`, { method: "PUT", body: JSON.stringify({ title_zh: $("#title-input").value }) });
    toast("中文标题已保存");
    await openTask(t.ref);
    if (state.query) runSearch();
  } catch (e) {
    toast("保存失败：" + e.message);
  }
}

async function openTermDialog(zh) {
  const form = $("#term-form");
  form.reset();
  form.zh.value = zh;
  const box = $("#term-suggestions");
  box.hidden = true;
  box.innerHTML = "";
  $("#term-dialog").showModal();
  // Mine likely manual wordings from the current vector hits; clicking one fills the input.
  box.hidden = false;
  box.innerHTML = `<span class="label">正在推测手册写法……</span>`;
  try {
    const params = new URLSearchParams({ zh, q: state.query });
    const data = await api("/api/suggest_term?" + params);
    if (!data.candidates.length) {
      box.innerHTML = `<span class="label">没有推测出候选写法，请在 PDF 里确认手册原文。</span>`;
      return;
    }
    box.innerHTML = `<span class="label">根据当前检索推测的手册写法，点击填入：</span>` +
      data.candidates.map((c) =>
        `<button type="button" class="suggestion" data-en="${esc(c.en)}" title="来自 ${esc(c.ref)}，语义相似度 ${c.sim}">${esc(c.en)}</button>`).join("");
  } catch (e) {
    box.innerHTML = `<span class="label">推测失败：${esc(e.message)}</span>`;
  }
}

async function saveTerm() {
  const form = $("#term-form");
  try {
    await api("/api/glossary", { method: "POST", body: JSON.stringify({ zh: form.zh.value, en: form.en.value, category: form.category.value }) });
    toast("已加入词典 glossary/user_glossary.csv");
    await runSearch();
    if (state.activeRef) openTask(state.activeRef);
  } catch (e) {
    toast("保存失败：" + e.message);
  }
}

async function sendFeedback(btn) {
  try {
    await api("/api/feedback", { method: "POST", body: JSON.stringify({ query: state.query, ref: btn.dataset.feedback }) });
    btn.textContent = "✓ 已记录";
    btn.disabled = true;
  } catch (e) {
    toast("记录失败：" + e.message);
  }
}

async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(text); return true; }
  } catch (e) { /* permission denied in some browsers: fall through */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { /* ignore */ }
  ta.remove();
  return ok;
}
document.addEventListener("click", (e) => {
  const el = e.target.closest(".copyable");
  if (!el) return;
  e.stopPropagation();
  e.preventDefault();
  copyText(el.dataset.copy).then((ok) =>
    toast(ok ? `已复制：${el.dataset.copy}` : `复制失败，请手动复制：${el.dataset.copy}`));
}, true);
document.addEventListener("click", async (e) => {
  const el = e.target.closest("button, .hit");
  if (!el) return;
  if (el.classList.contains("del-feedback")) {
    if (!confirm(`确定删除「${el.dataset.query}」的正确答案记录？`)) return;
    try {
      await api("/api/feedback?query=" + encodeURIComponent(el.dataset.query), { method: "DELETE" });
      toast("已删除，重新统计中……");
      openStats();
    } catch (err) { toast("删除失败：" + err.message); }
    return;
  }
  if (el.dataset.feedback) return sendFeedback(el);
  if (el.classList.contains("suggestion")) { $("#term-form").en.value = el.dataset.en; return; }
  if (el.dataset.term !== undefined && el.dataset.term !== "") return openTermDialog(el.dataset.term);
  if (el.dataset.open) return openTask(el.dataset.open);
  if (el.dataset.tab) { state.tab = el.dataset.tab; return renderDetail(); }
  if (el.id === "edit-title") return editTitle();
  if (el.id === "title-save") return saveTitle();
  if (el.id === "title-cancel") return renderDetail();
  if (el.classList.contains("hit")) return openTask(el.dataset.ref);
});
document.addEventListener("keydown", (e) => {
  if (e.target.id === "title-input" && e.key === "Enter") saveTitle();
  if (e.target.id === "title-input" && e.key === "Escape") renderDetail();
});
$("#search-form").addEventListener("submit", (e) => { e.preventDefault(); runSearch(); });
$("#aircraft").addEventListener("change", () => {
  localStorage.setItem("aircraft", $("#aircraft").value);
  if (state.query) runSearch();
});
$("#term-dialog").addEventListener("close", () => { if ($("#term-dialog").returnValue === "ok") saveTerm(); });
$("#stats-btn").addEventListener("click", openStats);
$("#stats-close").addEventListener("click", () => $("#stats-dialog").close());


// ---------- feedback stats ----------
async function openStats() {
  $("#stats-dialog").showModal();
  const body = $("#stats-body");
  body.innerHTML = `<div class="loading">正在用当前检索引擎回放评估……</div>`;
  try {
    const d = await api("/api/feedback_stats");
    if (!d.total) {
      body.innerHTML = `<p class="note">还没有积累正确答案。检索时点击结果上的“✓ 这是正确答案”，系统会记住它：相同或相似的查询再次出现时，确认过的任务会优先排到前面。</p>`;
      return;
    }
    const pct = (x) => x == null ? "-" : Math.round(x * 100) + "%";
    const rows = d.entries.map((e) => {
      const rank = e.rank == null ? `<span class="miss">未命中</span>`
        : e.rank === 1 ? `<span class="hit1">第1名</span>` : `第${e.rank}名`;
      return `<tr><td>${esc(e.query)}</td><td style="white-space:nowrap">${esc(e.ref)}</td><td>${rank}</td>
        <td><button class="link-btn del-feedback" data-query="${esc(e.query)}" title="删除这条记录（误点时用），它的提升效果立即消失" style="color:var(--bad)">×</button></td></tr>`;
    }).join("");
    body.innerHTML = `
      <p>已积累 <b>${d.total}</b> 条正确答案。用当前检索引擎回放：第1名命中 <b>${pct(d.top1)}</b>，前3名 ${pct(d.top3)}，前10名 ${pct(d.top10)}。</p>
      <p class="note">回放时相同/相似查询的正确答案会被“以往答案”机制提升，所以这里的命中率高于全新查询；价值在于发现仍然未命中的条目（说法差太远或手册版本变了）。</p>
      <table class="stats-table"><tr><th>查询</th><th>正确答案</th><th>当前排名</th><th></th></tr>${rows}</table>
      ${d.total > d.entries.length ? `<p class="note">只显示最近 ${d.entries.length} 条。</p>` : ""}`;
  } catch (e) {
    body.innerHTML = `<div class="notice">统计失败：${esc(e.message)}</div>`;
  }
}

// ---------- manual edition management ----------
const STAGE_LABELS = { copying: "复制手册文件", parsing: "解析手册（约半分钟）", embedding: "生成语义向量（约几分钟）", done: "完成", failed: "失败" };

function editionLabel(ed) {
  return ed ? `${ed.customized_for} 第${ed.issue_level}版` : "未导入";
}

async function refreshManualButton() {
  try {
    const data = await api("/api/editions");
    const active = data.editions.find((e) => e.key === (data.active?.fim) && e.status === "ready");
    $("#manual-btn").textContent = "手册：" + (active ? editionLabel(active) : "未导入");
    return data;
  } catch (e) {
    $("#manual-btn").textContent = "手册";
    return null;
  }
}

async function loadEditions() {
  const data = await api("/api/editions");
  renderEditions(data);
  const building = data.editions.some((e) => e.import && !["done", "failed"].includes(e.import.stage));
  clearTimeout(loadEditions.timer);
  if (building) loadEditions.timer = setTimeout(loadEditions, 1500);
  return data;
}

const TYPE_LABELS = { fim: "FIM", amm: "AMM", ssm: "SSM", wdm: "WDM", frm: "FRM" };

function renderEditions(data) {
  const box = $("#edition-list");
  if (!data.editions.length) {
    box.innerHTML = `<div class="no-edition-banner">还没有导入任何手册。请在下面导入现行有效的 FIM 手册。</div>`;
    return;
  }
  box.innerHTML = data.editions.map((ed) => {
    const imp = ed.import;
    const building = imp && !["done", "failed"].includes(imp.stage);
    const tags = [];
    if (ed.active) tags.push(`<span class="tag">现行有效</span>`);
    if (building) tags.push(`<span class="tag building">导入中</span>`);
    if (ed.status === "failed") tags.push(`<span class="tag failed">导入失败</span>`);
    const stats = ed.stats?.tasks ? `任务 ${ed.stats.tasks}｜故障代码 ${ed.stats.fault_codes}｜维护信息 ${ed.stats.maint_msgs}`
      : ed.stats?.amm_tasks ? `AMM 任务 ${ed.stats.amm_tasks}`
      : ed.stats?.figures ? `图纸 ${ed.stats.figures}`
      : ed.stats?.frm_entries ? `机组报告条目 ${ed.stats.frm_entries}` : "";
    const titles = ed.titles?.total ? `｜沿用校对标题 ${ed.titles.carried}/${ed.titles.total}${ed.titles.missing ? `（${ed.titles.missing} 条任务已不在本版）` : ""}` : "";
    const progress = building ? `<div class="meta">${esc(STAGE_LABELS[imp.stage] || imp.stage)}……</div>
      <div class="progress"><div style="width:${imp.stage === "embedding" ? Math.round(5 + imp.fraction * 95) : imp.stage === "parsing" ? 4 : 2}%"></div></div>` : "";
    const failed = ed.status === "failed" ? `<div class="meta" style="color:var(--bad)">${esc(ed.error || imp?.error || "")}</div>` : "";
    const ops = [];
    if (ed.status === "ready" && !ed.active) ops.push(`<button class="link-btn" data-activate="${esc(ed.key)}">设为现行版本</button>`);
    if (!ed.active && !building) ops.push(`<button class="link-btn" style="color:var(--bad)" data-delete="${esc(ed.key)}">删除</button>`);
    return `<div class="edition ${ed.active ? "active" : ""}">
      <div class="line1"><span class="tag" style="background:#eef0f2;color:var(--muted)">${esc(TYPE_LABELS[ed.manual_type] || ed.manual_type)}</span>
        <b>${esc(editionLabel(ed))}</b><span class="en">${esc(ed.identifier)}</span>${tags.join("")}</div>
      <div class="meta">颁发 ${esc((ed.issued || "").slice(0, 10))}｜适用 ${esc(ed.applicability)}｜导入于 ${esc((ed.imported_at || "").slice(0, 10))}</div>
      <div class="meta">${stats}${titles}</div>
      ${progress}${failed}
      <div class="ops">${ops.join("")}</div>
    </div>`;
  }).join("");
}

async function loadCandidates() {
  const box = $("#import-candidates");
  box.innerHTML = "";
  try {
    const data = await api("/api/editions/candidates");
    const fresh = data.candidates.filter((c) => !c.imported);
    if (!fresh.length) return;
    box.innerHTML = `<div class="hint" style="margin-bottom:4px">在“下载/桌面”检测到手册包，点击直接检查：</div>` +
      fresh.map((c) => `<button type="button" class="candidate" data-candidate="${esc(c.path)}">
        <b>${esc(TYPE_LABELS[c.manual_type] || c.manual_type)}</b> ${esc(c.label)}<span class="en">${esc(c.path.split("/").pop())}</span></button>`).join("");
  } catch (e) { /* scanning is best effort */ }
}

async function inspectManual() {
  const path = $("#import-path").value.trim();
  if (!path) return;
  const box = $("#inspect-result");
  box.hidden = false;
  box.innerHTML = `<div class="loading">检查中……</div>`;
  try {
    const meta = await api("/api/editions/inspect", { method: "POST", body: JSON.stringify({ path }) });
    const rows = [
      ["手册", `${meta.title}（${meta.identifier}）`], ["客户", meta.customized_for],
      ["修订版本", `第 ${meta.issue_level} 版`], ["颁发日期", (meta.issued || "").slice(0, 10)],
      ["适用机型", meta.applicability], ["适用机号", (meta.airplane_range || []).join("、")],
    ];
    box.innerHTML = `<table>${rows.map(([k, v]) => `<tr><td><b>${esc(k)}</b></td><td>${esc(v)}</td></tr>`).join("")}</table>
      ${(meta.warnings || []).map((w) => `<div class="warn">⚠ ${esc(w)}</div>`).join("")}
      <button id="confirm-import" type="button">确认导入（约需几分钟）</button>`;
  } catch (e) {
    box.innerHTML = `<div class="warn">${esc(e.message)}</div>`;
  }
}

async function confirmImport() {
  const path = $("#import-path").value.trim();
  try {
    await api("/api/editions/import", { method: "POST", body: JSON.stringify({ path }) });
    $("#inspect-result").hidden = true;
    $("#import-path").value = "";
    toast("开始导入，进度见上方列表");
    const before = await api("/api/editions");
    pollImportDone(before.active);
    loadEditions();
  } catch (e) {
    toast("导入失败：" + e.message);
  }
}

async function pollImportDone(activeBefore) {
  // When the build of the edition that is now active finishes, reload so everything refreshes.
  clearTimeout(pollImportDone.timer);
  pollImportDone.timer = setTimeout(async () => {
    const data = await api("/api/editions");
    const building = data.editions.some((e) => e.import && !["done", "failed"].includes(e.import.stage));
    if (building) return pollImportDone(activeBefore);
    const active = data.editions.find((e) => e.key === (data.active?.fim) && e.status === "ready");
    refreshManualButton();
    if (active && (!$("#aircraft").options.length || data.active !== activeBefore)) {
      toast("手册已就绪，正在刷新……");
      setTimeout(() => location.reload(), 800);
    }
  }, 2000);
}

document.addEventListener("click", async (e) => {
  const el = e.target.closest("button");
  if (!el) return;
  if (el.id === "manual-btn") { $("#manual-dialog").showModal(); loadEditions(); loadCandidates(); return; }
  if (el.dataset.candidate) {
    $("#import-path").value = el.dataset.candidate;
    inspectManual();
    return;
  }
  if (el.id === "manual-close") { $("#manual-dialog").close(); return; }
  if (el.id === "inspect-btn") return inspectManual();
  if (el.id === "confirm-import") return confirmImport();
  if (el.dataset.activate) {
    try {
      await api(`/api/editions/${encodeURIComponent(el.dataset.activate)}/activate`, { method: "POST" });
      toast("已切换现行版本，正在刷新……");
      setTimeout(() => location.reload(), 600);
    } catch (err) { toast("切换失败：" + err.message); }
    return;
  }
  if (el.dataset.delete) {
    if (!confirm(`确定删除版本 ${el.dataset.delete}？该版本的数据库和手册副本都会被删除。`)) return;
    try {
      await api(`/api/editions/${encodeURIComponent(el.dataset.delete)}`, { method: "DELETE" });
      toast("已删除");
      loadEditions();
    } catch (err) { toast("删除失败：" + err.message); }
  }
});
document.addEventListener("keydown", (e) => {
  if (e.target.id === "import-path" && e.key === "Enter") { e.preventDefault(); inspectManual(); }
});

window.addEventListener("hashchange", applyHash);

(async function init() {
  const data = await refreshManualButton();
  try {
    await loadAircraft();
  } catch (e) {
    $("#results").innerHTML = `<div class="no-edition-banner">${esc(e.message)}
      <button class="link-btn" onclick="document.querySelector('#manual-btn').click()">打开手册管理</button></div>`;
    $("#manual-dialog").showModal();
    loadEditions();
    return;
  }
  await applyHash();
})();
