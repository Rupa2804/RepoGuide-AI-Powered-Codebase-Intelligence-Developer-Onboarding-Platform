// Tab views: overview, architecture, dependencies, impact, onboarding.
import { api, stream } from "./api.js";
import { downloadSvg, renderDiagram } from "./diagram.js";
import { esc, h, icon, md, openSource, renderAnswer, toast } from "./render.js";

const STEPS = [["queued", "Queued"], ["cloning", "Cloning the repository"], ["indexing", "Reading files, symbols and imports"],
  ["ready", "Ready"]];

let filesCache = {};
async function files(pid) {
  if (!filesCache[pid]) filesCache[pid] = await api(`/api/projects/${pid}/files`);
  return filesCache[pid];
}

// ------------------------------------------------------------------ status

export function statusCard(view, p) {
  if (p.status === "error") {
    view.appendChild(h(`<div class="pad"><div class="status-card card">
        <h2 style="margin:0 0 8px;font-size:18px;font-weight:500">Analysis failed</h2>
        <p class="err">${esc(p.status_detail)}</p>
        <p class="muted small">Check the URL is a public repository, then delete this project and try again.</p></div></div>`));
    return;
  }
  const idx = STEPS.findIndex(([k]) => k === p.status);
  const items = STEPS.map(([k, label], i) =>
    `<li class="${i < idx ? "done" : i === idx ? "now" : ""}">${i < idx ? icon("check") : i === idx ? '<span class="spinner"></span>' : '<span class="pending"></span>'} ${label}</li>`).join("");
  view.appendChild(h(`<div class="pad"><div class="status-card">
      <h2 style="margin:0 0 4px;font-size:20px;font-weight:500">Analyzing ${esc(p.name)}</h2>
      <p class="muted small">${esc(p.status_detail || "")}</p>
      <ul class="progress">${items}</ul>
      <p class="muted small" style="margin-top:24px">Large repositories can take a few minutes to index. You can leave this page; work continues in the background.</p>
      </div></div>`));
}

// ------------------------------------------------------------------ overview

export function overview(view, p, ctx) {
  if (p.status !== "ready") return statusCard(view, p);
  const st = p.stats || {};
  const wrap = h(`<div class="pad"></div>`);
  if (p.status_detail) wrap.appendChild(h(`<div class="warning" style="margin-bottom:16px">${esc(p.status_detail)}</div>`));

  let side = null;
  if (p.kind === "git") {
    const fmt = (n) => (n ?? 0).toLocaleString("en-US");
    wrap.appendChild(h(`<div class="stats">
        <div class="card stat"><div class="k">Files indexed</div><div class="v">${fmt(st.files)}</div></div>
        <div class="card stat"><div class="k">Lines</div><div class="v">${fmt(st.lines)}</div></div>
        <div class="card stat"><div class="k">Symbols</div><div class="v">${fmt(st.symbols)}</div></div>
        <div class="card stat"><div class="k">Internal imports</div><div class="v">${fmt(st.dep_edges)}</div></div></div>`));
    if (st.truncated) wrap.appendChild(h(`<div class="warning" style="margin-bottom:12px">This repository is large: only part of it was indexed.</div>`));
    const grid = h(`<div class="overview-grid"><div class="lb-col"></div><div class="side-col"></div></div>`);
    grid.firstElementChild.appendChild(loadBearing(p, ctx));
    side = grid.lastElementChild;
    const langs = Object.entries(st.languages || {}).sort((a, b) => b[1] - a[1]);
    if (langs.length) {
      const bar = langs.map(([l, v]) => `<span style="flex:${v}" title="${esc(l)} ${v}%"></span>`).join("");
      const rows = langs.map(([l, v]) => `<li><span>${esc(l)}</span><span class="pct">${v}%</span></li>`).join("");
      side.appendChild(h(`<div class="card"><div class="card-head"><div><h3>Languages</h3><p>Share of indexed code</p></div></div>
          <div class="langbar">${bar}</div><ul class="lang-list">${rows}</ul></div>`));
    }
    wrap.appendChild(grid);
  }

  if (p.tech_stack?.length) {
    (side || wrap).appendChild(h(`<div class="section-title">Tech stack <span class="muted small">
        ${p.kind === "git" ? "detected from manifests, click to see the proof" : "mentioned in the README, click to see where"}</span></div>`));
    const chips = h(`<div class="chips"></div>`);
    for (const t of p.tech_stack) {
      const c = h(`<button class="chip">${esc(t.name)} <small>${esc(t.category)}</small></button>`);
      c.title = `${t.evidence.path}:${t.evidence.line}`;
      c.onclick = () => openSource(p.id, t.evidence.path, t.evidence.line, t.evidence.line, t.url);
      chips.appendChild(c);
    }
    (side || wrap).appendChild(chips);
  }
  if (st.entry_points?.length) {
    (side || wrap).appendChild(h(`<div class="section-title">Likely entry points</div>`));
    const chips = h(`<div class="chips"></div>`);
    for (const e of st.entry_points) {
      const c = h(`<button class="chip mono">${esc(e)}</button>`);
      c.onclick = () => openSource(p.id, e, 1, 1);
      chips.appendChild(c);
    }
    (side || wrap).appendChild(chips);
  }

  wrap.appendChild(h(`<div class="section-title">Overview <span class="muted small">written by the model, grounded in the sources cited</span></div>`));
  const card = h(`<div class="card"></div>`);
  const ov = p.overview || {};
  if (ov.pending) card.appendChild(h(`<div class="stage"><span class="spinner"></span> The model is writing the overview. Chat, diagrams and impact analysis already work.</div>`));
  else if (ov.content) renderAnswer(card, ov, p.id);
  else card.appendChild(h(`<p class="muted">${esc(ov.error || "No overview available.")}</p>`));
  wrap.appendChild(card);
  const askBtn = h(`<p style="margin-top:16px"><button class="btn">${icon("message")} Ask a question about this project</button></p>`);
  askBtn.querySelector("button").onclick = () => ctx.go(p.id, "chat");
  wrap.appendChild(askBtn);
  view.appendChild(wrap);
}

// The overview's one chart: files the rest of the codebase leans on, from real import edges.
function loadBearing(p, ctx) {
  const rows = p.load_bearing || [];
  const card = h(`<div class="card"><div class="card-head">
      <div><h3>Load-bearing files</h3><p>How many files depend on each one through imports</p></div>
      <div class="lb-legend"><span><i style="background:var(--step-2)"></i>Direct</span><span><i style="background:var(--step-1)"></i>Through other files</span></div>
    </div></div>`);
  if (!rows.length) {
    card.appendChild(h(`<p class="lb-empty">No internal imports were resolved, so there is nothing to rank. The dependency tab explains why.</p>`));
    return card;
  }
  const max = Math.max(...rows.map((r) => r.total), 1);
  const step = max <= 4 ? 1 : Math.ceil(max / 4);
  const top = step * Math.ceil(max / step);
  const ticks = Array.from({ length: top / step + 1 }, (_, i) => i * step);
  const base = (path) => path.split("/").pop();
  const clash = new Set(rows.map((r) => base(r.path)).filter((b, i, all) => all.indexOf(b) !== i));
  const short = (path) => (clash.has(base(path)) ? path.split("/").slice(-2).join("/") : base(path));
  const chart = h(`<div class="lb-chart"><div class="lb-grid">${ticks.map(() => "<i></i>").join("")}</div></div>`);
  rows.forEach((r, i) => {
    const row = h(`<button class="lb-row${i === 0 ? " lead" : ""}" title="${esc(r.path)}: ${r.direct} direct, ${r.total} in total. Click to analyze the impact of changing it">
        <span class="path">${esc(short(r.path))}</span>
        <span class="track"><span class="bar" style="width:${(r.total / top) * 100}%"><span class="direct" style="width:${(r.direct / Math.max(r.total, 1)) * 100}%"></span></span></span>
        <span class="n">${r.total}</span></button>`);
    row.onclick = () => { ctx.state.impactTarget = r.path; ctx.go(p.id, "impact"); };
    chart.appendChild(row);
  });
  chart.appendChild(h(`<div class="lb-axis"><span></span><span class="ticks">${ticks.map((t) => `<span>${t}</span>`).join("")}</span><span></span></div>`));
  card.appendChild(chart);
  return card;
}

// ------------------------------------------------------------------ architecture

function nodeActions(p, ctx, meta, extra = []) {
  const isFile = meta.path && /\.[\w]+$/.test(meta.path);
  const acts = [];
  if (isFile) acts.push({ label: "Open code", run: () => openSource(p.id, meta.path, 1, 1, meta.url) });
  if (meta.url) acts.push({ label: "View on remote", run: () => window.open(meta.url, "_blank", "noopener") });
  acts.push({ label: "Ask about this", run: () => ctx.ask(`Explain the "${meta.label}" component${meta.path ? ` (\`${meta.path}\`)` : ""}: what it does, how it connects to the rest of the system, and where its key code is.`) });
  if (isFile) acts.push({ label: "Impact of changing it", run: () => { ctx.state.impactTarget = meta.path; ctx.go(p.id, "impact"); } });
  return [...acts, ...extra];
}

export function architecture(view, p, ctx) {
  view.style.overflow = "hidden";
  const el = h(`<div class="diagram-page">
      <div class="diagram-toolbar">
        <b class="title">Architecture</b><span class="badge muted small"></span><span class="grow"></span>
        <button class="btn sm" data-act="regen" title="Ask the model to redesign the diagram">Regenerate</button>
        <button class="btn sm" data-act="static" title="Deterministic view built from directories and imports">Structure view</button>
        <button class="btn sm" data-act="copy">Copy Mermaid</button>
        <button class="btn sm" data-act="svg">Download SVG</button>
      </div>
      <div class="diagram-wrap"></div></div>`);
  view.appendChild(el);
  const wrap = el.querySelector(".diagram-wrap");
  let current = null, svgText = "";

  async function load(qs = "") {
    wrap.innerHTML = `<div class="center-msg"><span class="spinner"></span><b>Designing the architecture diagram…</b>
        <span class="small">The model reads the file tree, README and entry points.</span></div>`;
    el.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try {
      current = await api(`/api/projects/${p.id}/architecture${qs}`);
      el.querySelector(".title").textContent = current.title || "Architecture";
      el.querySelector(".badge").textContent = current.source === "ai"
        ? `AI-designed · ${current.verified_links || ""} components linked to verified paths`
        : "Built from directory structure and imports";
      if (current.warning) toast(current.warning, 5000);
      const r = await renderDiagram(wrap, current.mermaid, current.nodes, (meta) => nodeActions(p, ctx, meta));
      svgText = r?.svgText || "";
    } catch (e) {
      wrap.innerHTML = `<div class="center-msg"><b class="err">${esc(e.message)}</b></div>`;
    } finally {
      el.querySelectorAll("button").forEach((b) => (b.disabled = false));
    }
  }
  el.querySelector('[data-act="regen"]').onclick = () => load("?regenerate=true");
  el.querySelector('[data-act="static"]').onclick = () => load("?static=true");
  el.querySelector('[data-act="copy"]').onclick = () => current && navigator.clipboard.writeText(current.mermaid).then(() => toast("Mermaid code copied"));
  el.querySelector('[data-act="svg"]').onclick = () => svgText && downloadSvg(svgText, `${p.name}-architecture`);
  load();
}

// ------------------------------------------------------------------ dependencies

export function dependencies(view, p, ctx) {
  view.style.overflow = "hidden";
  const el = h(`<div class="diagram-page">
      <div class="diagram-toolbar">
        <nav class="crumbs"></nav><span class="info muted small"></span><span class="grow"></span>
        <input class="input" list="depFiles" placeholder="Focus on a file or folder" style="width:260px;height:28px;padding:0 8px">
        <datalist id="depFiles"></datalist>
        <button class="btn sm" data-act="focus">Focus</button>
        <label class="toggle small" title="Show test files"><input type="checkbox" data-act="tests"> Tests</label>
        <label class="toggle small" title="Also draw links already implied by a longer path"><input type="checkbox" data-act="all"> All links</label>
        <button class="btn sm" data-act="svg">Download SVG</button>
      </div>
      <div class="diagram-wrap"></div>
      <div class="diagram-foot muted small hidden"></div></div>`);
  view.appendChild(el);
  const wrap = el.querySelector(".diagram-wrap");
  const input = el.querySelector("input.input");
  const tests = el.querySelector('[data-act="tests"]');
  const allLinks = el.querySelector('[data-act="all"]');
  const crumbs = el.querySelector(".crumbs");
  const foot = el.querySelector(".diagram-foot");
  let svgText = "";
  let current = "";
  files(p.id).then((fs) => {
    const dirs = new Set();
    fs.forEach((f) => { const parts = f.path.split("/"); for (let i = 1; i < parts.length; i++) dirs.add(parts.slice(0, i).join("/")); });
    el.querySelector("datalist").innerHTML = [...[...dirs].sort().map((d) => d + "/"), ...fs.map((f) => f.path)]
      .map((v) => `<option value="${esc(v)}">`).join("");
  });

  function paintCrumbs(d) {
    const parts = [`<button class="crumb" data-to="">Dependency graph</button>`];
    if (d.focus) parts.push(`<span class="sep">/</span><span class="crumb on">${esc(d.focus)}</span>`);
    crumbs.innerHTML = parts.join("");
    crumbs.querySelector("[data-to]").onclick = () => { input.value = ""; load(""); };
  }

  async function load(focus = "") {
    current = focus.replace(/\/+$/, "");
    wrap.innerHTML = `<div class="center-msg"><span class="spinner"></span></div>`;
    try {
      const q = new URLSearchParams();
      if (current) q.set("focus", current);
      if (tests.checked) q.set("tests", "true");
      if (allLinks.checked) q.set("all", "true");
      const d = await api(`/api/projects/${p.id}/dependencies?${q}`);
      paintCrumbs(d);
      el.querySelector(".info").textContent = d.summary || "";
      const ext = Object.keys(d.external || {}).slice(0, 14);
      const bits = [];
      if (ext.length) bits.push(`External packages: ${ext.join(", ")}`);
      if (d.hidden_tests) bits.push(`${d.hidden_tests} test files hidden`);
      foot.textContent = bits.join(" · ");
      foot.classList.toggle("hidden", !bits.length);
      if (d.empty || !d.mermaid) {
        wrap.innerHTML = `<div class="center-msg"><b>${esc(d.summary || "No internal imports were found")}</b><span class="small">The project may be a single module, or written in a language whose imports can't be resolved to files.</span></div>`;
        return;
      }
      const r = await renderDiagram(wrap, d.mermaid, d.nodes, (meta) => meta.kind === "other" ? [] : meta.kind === "module"
        ? [{ label: "Open this module", run: () => { input.value = meta.path + "/"; load(meta.path); } },
           ...(meta.url ? [{ label: "View on remote", run: () => window.open(meta.url, "_blank", "noopener") }] : []),
           { label: "Ask about this", run: () => ctx.ask(`What does the \`${meta.path}\` folder do, and how does the rest of the code use it?`) }]
        : nodeActions(p, ctx, meta, meta.path === current ? [] : [{ label: "Show its imports", run: () => { input.value = meta.path; load(meta.path); } }]));
      svgText = r?.svgText || "";
    } catch (e) {
      wrap.innerHTML = `<div class="center-msg"><b class="err">${esc(e.message)}</b></div>`;
    }
  }
  el.querySelector('[data-act="focus"]').onclick = () => load(input.value.trim());
  input.onkeydown = (e) => { if (e.key === "Enter") load(input.value.trim()); };
  tests.onchange = allLinks.onchange = () => load(current);
  el.querySelector('[data-act="svg"]').onclick = () => svgText && downloadSvg(svgText, `${p.name}-dependencies`);
  load();
}

// ------------------------------------------------------------------ impact

export function impactSummaryCard(r, p) {
  const fileBtn = (path, line) => `<button class="link-btn" data-path="${esc(path)}" data-line="${line || 1}">${esc(path)}${line ? ":" + line : ""}</button>`;
  const card = h(`<div class="card" style="margin-bottom:16px">
      <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap">
        <span class="risk ${r.risk}">${r.risk} risk</span>
        <span class="small muted">Static analysis: ${r.direct.length} direct, ${r.transitive.length} indirect dependents, ${r.tests.length} related tests</span>
      </div>
      ${(r.warnings || []).map((w) => `<div class="warning">${md(w).replace(/^<p>|<\/p>\s*$/g, "")}</div>`).join("")}
      <div class="grid2" style="margin-top:12px">
        <div><div class="section-title" style="margin-top:0">Directly affected</div>
          <ul class="list">${r.direct.slice(0, 15).map((d) => `<li>${fileBtn(d.path)}</li>`).join("") || '<li class="muted">None found</li>'}</ul></div>
        <div><div class="section-title" style="margin-top:0">Indirectly affected</div>
          <ul class="list">${r.transitive.slice(0, 15).map((d) => `<li>${fileBtn(d.path)} <span class="muted small">depth ${d.depth}</span></li>`).join("") || '<li class="muted">None found</li>'}</ul></div>
      </div>
      ${r.tests.length ? `<div class="section-title">Tests to run</div><ul class="list">${r.tests.map((t) => `<li>${fileBtn(t)}</li>`).join("")}</ul>` : ""}
      ${r.references.length ? `<details style="margin-top:12px"><summary class="small">${r.references.length} reference lines</summary>
        <ul class="list">${r.references.map((x) => `<li>${fileBtn(x.path, x.line)} <code class="small muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(x.text)}</code></li>`).join("")}</ul></details>` : ""}
    </div>`);
  card.querySelectorAll(".link-btn").forEach((b) => {
    const line = Number(b.dataset.line);
    b.onclick = () => openSource(p.id, b.dataset.path, line, line);
  });
  return card;
}

export function impact(view, p, ctx) {
  const el = h(`<div class="pad">
      <h2 style="margin:0 0 4px;font-size:20px;font-weight:500">Change impact analysis</h2>
      <p class="muted small" style="margin:0 0 16px">Choose files or functions/classes you plan to change. RepoGuide finds every dependent through imports and references, then explains the risk.</p>
      <div class="card">
        <label class="field" style="margin-top:0">What will you change?</label>
        <div style="display:flex;gap:8px"><input class="input" list="impactFiles" placeholder="File path, function or class name (path::name for one definition)">
          <datalist id="impactFiles"></datalist><button class="btn" data-act="add">Add</button></div>
        <div class="chips targets" style="margin-top:8px"></div>
        <label class="field">Describe the change (optional)</label>
        <textarea class="textarea" style="min-height:72px;font-family:var(--sans);font-size:14px" placeholder="e.g. Rename the user_id column to account_id and make it required"></textarea>
        <div style="margin-top:12px;display:flex;gap:8px;align-items:center">
          <button class="btn primary" data-act="run">Analyze impact</button><span class="muted small">Uses the explanation level selected at the top</span></div>
      </div>
      <div class="result" style="margin-top:16px"></div></div>`);
  view.appendChild(el);
  const input = el.querySelector("input");
  const chips = el.querySelector(".targets");
  const targets = [];
  files(p.id).then((fs) => { el.querySelector("datalist").innerHTML = fs.map((f) => `<option value="${esc(f.path)}">`).join(""); });
  const paint = () => {
    chips.innerHTML = "";
    targets.forEach((t, i) => {
      const c = h(`<span class="chip mono">${esc(t)} <button class="del" style="opacity:1" aria-label="Remove">${icon("x")}</button></span>`);
      c.querySelector("button").onclick = () => { targets.splice(i, 1); paint(); };
      chips.appendChild(c);
    });
  };
  const add = () => { const v = input.value.trim(); if (v && !targets.includes(v) && targets.length < 6) targets.push(v); input.value = ""; paint(); };
  el.querySelector('[data-act="add"]').onclick = add;
  input.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } };
  if (ctx.state.impactTarget) { targets.push(ctx.state.impactTarget); ctx.state.impactTarget = null; paint(); }

  const result = el.querySelector(".result");
  const runBtn = el.querySelector('[data-act="run"]');
  runBtn.onclick = async () => {
    if (input.value.trim()) add();
    const description = el.querySelector("textarea").value.trim();
    if (!targets.length && !description) return toast("Add a file or symbol, or describe the change.");
    runBtn.disabled = true;
    result.innerHTML = `<div class="stage"><span class="spinner"></span> Tracing dependents…</div>`;
    const answer = h(`<div class="card"></div>`);
    let buf = "", last = 0;
    try {
      await stream(`/api/projects/${p.id}/impact`, { targets, description, level: ctx.state.level }, (ev) => {
        if (ev.type === "impact") { result.innerHTML = ""; result.appendChild(impactSummaryCard(ev.report, p)); result.appendChild(answer);
          answer.innerHTML = `<div class="stage"><span class="spinner"></span> Explaining the impact…</div>`; }
        else if (ev.type === "token") { buf += ev.text; if (Date.now() - last > 100) { last = Date.now(); answer.innerHTML = ""; answer.appendChild(md(buf)); } }
        else if (ev.type === "done") renderAnswer(answer, ev, p.id);
        else if (ev.type === "error") { (answer.isConnected ? answer : result).innerHTML = `<p class="err">${esc(ev.message)}</p>`; }
      });
    } catch (e) {
      result.innerHTML = `<p class="err">${esc(e.message)}</p>`;
    } finally {
      runBtn.disabled = false;
    }
  };
}

// ------------------------------------------------------------------ onboarding

export function onboarding(view, p, ctx) {
  const key = `rg-onb-${p.id}`;
  const done = new Set(JSON.parse(localStorage.getItem(key) || "[]"));
  const el = h(`<div class="pad">
      <div style="display:flex;align-items:flex-start;gap:12px">
        <div style="flex:1"><h2 style="margin:0 0 4px;font-size:20px;font-weight:500">Developer onboarding</h2>
        <p class="muted small" style="margin:0">A guided path through the codebase. Tick files off as you read them; ask about any of them in chat.</p></div>
        <button class="btn sm" data-act="regen">Regenerate</button>
      </div>
      <div class="section-title">Reading path <span class="progress-count muted small"></span></div>
      <div class="card path"><div class="stage"><span class="spinner"></span> Building reading path…</div></div>
      <div class="section-title">Guide <span class="muted small">${esc(ctx.state.level)} level</span></div>
      <div class="card guide"><div class="stage"><span class="spinner"></span> Writing the onboarding guide…</div></div></div>`);
  view.appendChild(el);
  const pathBox = el.querySelector(".path");
  const guide = el.querySelector(".guide");

  function paintPath(items) {
    pathBox.innerHTML = "";
    const count = () => (el.querySelector(".progress-count").textContent = `${items.filter((i) => done.has(i.path)).length}/${items.length} read`);
    items.forEach((it, i) => {
      const row = h(`<div class="path-item ${done.has(it.path) ? "done" : ""}">
          <input type="checkbox" ${done.has(it.path) ? "checked" : ""}>
          <div class="body"><span class="muted small mono">${i + 1}.</span> <button class="link-btn">${esc(it.path)}</button>
            <div class="small muted">${esc(it.language)} · ${it.lines} lines${it.symbols.length ? " · " + it.symbols.map(esc).join(", ") : ""}</div></div>
          <button class="btn sm">Explain</button></div>`);
      row.querySelector("input").onchange = (e) => {
        e.target.checked ? done.add(it.path) : done.delete(it.path);
        localStorage.setItem(key, JSON.stringify([...done]));
        row.classList.toggle("done", e.target.checked);
        count();
      };
      row.querySelector(".link-btn").onclick = () => openSource(p.id, it.path, 1, 1);
      row.querySelector(".btn").onclick = () => ctx.ask(`I'm new to this codebase. Explain \`${it.path}\`: what it is responsible for, its key functions, and how it fits into the rest of the project.`);
      pathBox.appendChild(row);
    });
    count();
  }

  async function load(regenerate = false) {
    let buf = "", last = 0;
    guide.innerHTML = `<div class="stage"><span class="spinner"></span> Writing the onboarding guide…</div>`;
    try {
      await stream(`/api/projects/${p.id}/onboarding?level=${ctx.state.level}${regenerate ? "&regenerate=true" : ""}`, undefined, (ev) => {
        if (ev.type === "reading_path") paintPath(ev.items);
        else if (ev.type === "token") { buf += ev.text; if (Date.now() - last > 100) { last = Date.now(); guide.innerHTML = ""; guide.appendChild(md(buf)); } }
        else if (ev.type === "done") renderAnswer(guide, ev, p.id);
        else if (ev.type === "error") guide.innerHTML = `<p class="err">${esc(ev.message)}</p>`;
      });
    } catch (e) {
      guide.innerHTML = `<p class="err">${esc(e.message)}</p>`;
    }
  }
  el.querySelector('[data-act="regen"]').onclick = () => load(true);
  load();
}
