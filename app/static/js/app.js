// RepoGuide app shell: routing, sidebar, new-project modal and chat.
import { api, stream } from "./api.js";
import { closeDrawer, esc, h, icon, md, relDays, renderAnswer, toast } from "./render.js";
import * as views from "./views.js";

const $ = (id) => document.getElementById(id);

export const state = {
  projects: [],
  chats: {},            // projectId -> [chat]
  project: null,        // detail of the current project
  chatId: null,
  tab: "chat",
  level: localStorage.getItem("rg-level") || "balanced",
  streaming: null,      // AbortController
  pollTimer: null,
};

const TABS_GIT = [["chat", "Chat"], ["overview", "Overview"], ["architecture", "Architecture"],
  ["dependencies", "Dependencies"], ["impact", "Impact"], ["onboarding", "Onboarding"]];
const TABS_README = [["chat", "Chat"], ["overview", "Overview"]];
const BUSY = new Set(["queued", "cloning", "indexing", "analyzing"]);

// ------------------------------------------------------------------ routing

export function go(projectId, tab = "chat", chatId = null) {
  const hash = projectId ? `#/p/${projectId}/${tab}${chatId ? "/" + chatId : ""}` : "#/";
  if (location.hash !== hash) location.hash = hash;
  else route();
}

async function route() {
  const m = location.hash.match(/^#\/p\/(\w+)(?:\/(\w+))?(?:\/(\w+))?/);
  if (state.streaming) { state.streaming.abort(); state.streaming = null; }
  clearInterval(state.pollTimer);
  closeDrawer();
  if (!m) {
    state.project = null; state.chatId = null;
    renderSidebar();
    renderWelcome();
    return;
  }
  const [, pid, tab = "chat", cid = null] = m;
  try {
    if (!state.project || state.project.id !== pid) state.project = await api(`/api/projects/${pid}`);
  } catch (e) {
    toast(e.message);
    return go(null);
  }
  state.tab = tab;
  state.chatId = tab === "chat" ? cid : state.chatId;
  if (!state.chats[pid]) await loadChats(pid);
  renderSidebar();
  renderTopbar();
  renderView();
  if (needsPolling(state.project)) startPolling();
}

const needsPolling = (p) => BUSY.has(p.status) || p.overview?.pending;

function startPolling() {
  clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    const pid = state.project?.id;
    if (!pid) return clearInterval(state.pollTimer);
    const p = await api(`/api/projects/${pid}`).catch(() => null);
    if (!p || state.project?.id !== pid) return;
    const changed = p.status !== state.project.status || p.status_detail !== state.project.status_detail
      || !!p.overview?.pending !== !!state.project.overview?.pending;
    state.project = p;
    if (changed) {
      if (state.streaming && state.tab === "chat") return; // don't interrupt a streaming answer
      const i = state.projects.findIndex((x) => x.id === pid);
      if (i >= 0) state.projects[i] = { ...state.projects[i], status: p.status };
      renderSidebar();
      renderTopbar();
      renderView();
    }
    if (!needsPolling(p)) clearInterval(state.pollTimer);
  }, 3000);
}

// ------------------------------------------------------------------ sidebar

async function loadProjects() {
  state.projects = await api("/api/projects");
}

async function loadChats(pid) {
  state.chats[pid] = await api(`/api/projects/${pid}/chats`).catch(() => []);
}

function statusDot(s) {
  return s === "ready" ? "ready" : s === "error" ? "error" : "busy";
}

function renderSidebar() {
  const list = $("projectList");
  list.innerHTML = "";
  if (!state.projects.length) {
    list.appendChild(h(`<p class="muted small" style="padding:8px">No projects yet.</p>`));
    return;
  }
  list.appendChild(h(`<div class="side-label">Projects</div>`));
  for (const p of state.projects) {
    const active = state.project?.id === p.id;
    const row = h(`<div class="proj ${active ? "active" : ""}" title="${esc(p.source_url || p.name)}">
        <span class="dot ${statusDot(p.status)}"></span>
        <span class="name">${esc(p.name)}</span>
        <button class="del" title="Delete project" aria-label="Delete project">${icon("x")}</button></div>`);
    row.onclick = () => go(p.id, active ? state.tab : "chat");
    row.querySelector(".del").onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Delete "${p.name}" and all its chats?`)) return;
      await api(`/api/projects/${p.id}`, { method: "DELETE" });
      state.projects = state.projects.filter((x) => x.id !== p.id);
      if (active) go(null); else renderSidebar();
    };
    list.appendChild(row);
    if (active) {
      const chats = h(`<div class="chats"></div>`);
      const nc = h(`<div class="chat-item">${icon("plus")}<span>New chat</span></div>`);
      nc.onclick = () => go(p.id, "chat");
      chats.appendChild(nc);
      for (const c of state.chats[p.id] || []) {
        const item = h(`<div class="chat-item ${state.chatId === c.id && state.tab === "chat" ? "active" : ""}">
            <span>${esc(c.title)}</span><button class="del" title="Delete chat" aria-label="Delete chat">${icon("x")}</button></div>`);
        item.onclick = () => go(p.id, "chat", c.id);
        item.querySelector(".del").onclick = async (e) => {
          e.stopPropagation();
          await api(`/api/chats/${c.id}`, { method: "DELETE" });
          state.chats[p.id] = state.chats[p.id].filter((x) => x.id !== c.id);
          if (state.chatId === c.id) go(p.id, "chat"); else renderSidebar();
        };
        chats.appendChild(item);
      }
      list.appendChild(chats);
    }
  }
}

// ------------------------------------------------------------------ topbar

function renderTopbar() {
  const p = state.project;
  const tabs = $("tabs");
  tabs.innerHTML = "";
  $("levelSeg").classList.toggle("hidden", !p);
  if (!p) {
    $("projectTitle").textContent = "New project";
    $("projectMeta").textContent = "";
    return;
  }
  $("projectTitle").textContent = p.name;
  const bits = [p.kind === "git" ? "Git repository" : "README"];
  if (p.branch) bits.push(`${p.branch}@${(p.commit_sha || "").slice(0, 7)}`);
  bits.push(relDays(p.expires_at));
  $("projectMeta").innerHTML = p.source_url
    ? `<a href="${esc(p.source_url)}" target="_blank" rel="noopener">${esc(p.source_url.replace(/^https?:\/\//, ""))}</a> · ${esc(bits.slice(1).join(" · "))}`
    : esc(bits.join(" · "));
  for (const [key, label] of p.kind === "git" ? TABS_GIT : TABS_README) {
    const b = h(`<button class="tab ${state.tab === key ? "active" : ""}">${label}</button>`);
    b.onclick = () => go(p.id, key, key === "chat" ? state.chatId : null);
    tabs.appendChild(b);
  }
}

function initLevel() {
  const seg = $("levelSeg");
  const paint = () => seg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.level === state.level));
  seg.querySelectorAll("button").forEach((b) => {
    b.onclick = () => { state.level = b.dataset.level; localStorage.setItem("rg-level", state.level); paint(); };
  });
  paint();
}

// ------------------------------------------------------------------ views

function renderView() {
  const view = $("view");
  view.innerHTML = "";
  view.style.overflow = "";
  const p = state.project;
  if (p.status !== "ready" && state.tab !== "overview") return views.statusCard(view, p);
  const ctx = { state, go, ask };
  switch (state.tab) {
    case "overview": return views.overview(view, p, ctx);
    case "architecture": return views.architecture(view, p, ctx);
    case "dependencies": return views.dependencies(view, p, ctx);
    case "impact": return views.impact(view, p, ctx);
    case "onboarding": return views.onboarding(view, p, ctx);
    default: return renderChat(view);
  }
}

function renderWelcome() {
  renderTopbar();
  const view = $("view");
  view.innerHTML = "";
  const el = h(`<div class="pad"><div class="empty-chat">
      <h2>What would you like to understand?</h2>
      <p class="muted">Add a public git repository or a README to get started.</p>
      <div style="display:flex;gap:12px;justify-content:center;margin-top:24px">
        <button class="btn primary" data-mode="git">Analyze a repository</button>
        <button class="btn" data-mode="readme">Start from a README</button>
      </div></div></div>`);
  el.querySelectorAll("button").forEach((b) => (b.onclick = () => openNewProject(b.dataset.mode)));
  view.appendChild(el);
}

// ------------------------------------------------------------------ chat

const SUGGEST = {
  git: ["What does this project do, and how is it structured?", "Walk me through what happens when the app starts.",
    "How do I set up and run this locally?", "Which files should I read first, and why?"],
  readme: ["Explain this project as if I'm new to it.", "What tech stack does it use?",
    "How do I install and run it?", "What are the main features?"],
};

async function renderChat(view) {
  const p = state.project;
  const el = h(`<div class="chat-view">
      <div class="messages"><div class="messages-inner"></div></div>
      <div class="composer"><div class="composer-inner">
        <div class="composer-field"><textarea rows="1" placeholder="Ask about ${esc(p.name)}"></textarea>
        <button class="btn primary sm send">Send</button></div>
        <div class="hint">Answers cite the code they rely on. Anything that can't be verified is flagged. Model: ${esc(window.RG.model)}</div>
      </div></div></div>`);
  view.appendChild(el);
  const inner = el.querySelector(".messages-inner");
  const ta = el.querySelector("textarea");
  const send = el.querySelector(".send");

  ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 220) + "px"; });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
  });
  send.onclick = () => (state.streaming ? state.streaming.abort() : submit());

  if (state.chatId) {
    try {
      const chat = await api(`/api/chats/${state.chatId}`);
      for (const m of chat.messages) inner.appendChild(messageEl(m));
    } catch (e) {
      toast(e.message);
      return go(p.id, "chat");
    }
  } else {
    const empty = h(`<div class="empty-chat"><h2>Ask about ${esc(p.name)}</h2>
        <p class="muted">Pick a starting point or type your own question</p><div class="suggestions"></div></div>`);
    for (const s of SUGGEST[p.kind]) {
      const b = h(`<button class="suggestion">${esc(s)}</button>`);
      b.onclick = () => { ta.value = s; submit(); };
      empty.querySelector(".suggestions").appendChild(b);
    }
    inner.appendChild(empty);
  }
  scrollBottom(el);
  if (state.pendingQuestion) { ta.value = state.pendingQuestion; state.pendingQuestion = null; submit(); }
  else ta.focus();

  async function submit() {
    const text = ta.value.trim();
    if (!text || state.streaming) return;
    ta.value = ""; ta.style.height = "auto";
    if (!state.chatId) {
      const chat = await api(`/api/projects/${p.id}/chats`, { method: "POST" });
      state.chatId = chat.id;
      state.chats[p.id] = [chat, ...(state.chats[p.id] || [])];
      history.replaceState(null, "", `#/p/${p.id}/chat/${chat.id}`);
      inner.innerHTML = "";
    }
    inner.appendChild(messageEl({ role: "user", content: text }));
    const { node, body, stage } = assistantShell();
    inner.appendChild(node);
    scrollBottom(el);

    const ctrl = new AbortController();
    state.streaming = ctrl;
    send.textContent = "Stop";
    let buf = "", last = 0, impactCard = null;
    try {
      await stream(`/api/chats/${state.chatId}/messages`, { content: text, level: state.level }, (ev) => {
        if (ev.type === "impact") {
          impactCard = views.impactSummaryCard(ev.report, p);
        } else if (ev.type === "sources") {
          stage.innerHTML = `<span class="spinner"></span> Read ${ev.sources.length} source${ev.sources.length === 1 ? "" : "s"} from the codebase, writing answer…`;
        } else if (ev.type === "token") {
          buf += ev.text;
          if (Date.now() - last > 90) {
            last = Date.now();
            stage.classList.add("hidden");
            body.innerHTML = "";
            body.appendChild(md(buf));
            scrollBottom(el, true);
          }
        } else if (ev.type === "done") {
          stage.remove();
          renderAnswer(body, ev, p.id);
          if (impactCard) body.prepend(impactCard);
        } else if (ev.type === "error") {
          stage.remove();
          body.innerHTML = `<p class="err">${esc(ev.message)}</p>`;
        }
      }, ctrl.signal);
    } catch (e) {
      if (e.name !== "AbortError") body.innerHTML = `<p class="err">${esc(e.message)}</p>`;
      else { stage.remove(); body.appendChild(h(`<p class="muted small">Stopped.</p>`)); }
    } finally {
      state.streaming = null;
      send.textContent = "Send";
      const c = (state.chats[p.id] || []).find((x) => x.id === state.chatId);
      if (c && c.title === "New chat") { c.title = text.split("\n")[0].slice(0, 80); }
      renderSidebar();
      scrollBottom(el, true);
    }
  }
}

function assistantShell() {
  const node = h(`<div class="msg assistant"><div class="who">RepoGuide</div><div class="answer"></div>
      <div class="stage"><span class="spinner"></span> Searching the codebase…</div></div>`);
  return { node, body: node.querySelector(".answer"), stage: node.querySelector(".stage") };
}

function messageEl(m) {
  if (m.role === "user") return h(`<div class="msg user"><div class="bubble">${esc(m.content)}</div></div>`);
  const node = h(`<div class="msg assistant"><div class="who">RepoGuide</div><div class="answer"></div></div>`);
  renderAnswer(node.querySelector(".answer"), { content: m.content, citations: m.citations || [] }, state.project.id);
  return node;
}

function scrollBottom(el, smooth = false) {
  const box = el.querySelector(".messages");
  const near = box.scrollHeight - box.scrollTop - box.clientHeight < 200;
  if (!smooth || near) box.scrollTo({ top: box.scrollHeight });
}

/** Open a fresh chat and ask a question (used by diagrams, onboarding, etc.). */
export function ask(question) {
  state.pendingQuestion = question;
  state.chatId = null;
  go(state.project.id, "chat");
}

// ------------------------------------------------------------------ new project modal

function openNewProject(mode = "git") {
  const node = $("newProjectTpl").content.firstElementChild.cloneNode(true);
  document.body.appendChild(node);
  const form = node.querySelector("form");
  const err = node.querySelector("#newErr");
  let current = mode, file = null;
  const setMode = (m) => {
    current = m;
    node.querySelectorAll(".mode-tab").forEach((b) => b.classList.toggle("on", b.dataset.mode === m));
    node.querySelectorAll("[data-pane]").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== m));
    (m === "git" ? node.querySelector("#gitUrl") : node.querySelector("#readmeText")).focus();
  };
  node.querySelectorAll(".mode-tab").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
  const close = () => node.remove();
  node.querySelectorAll("[data-close]").forEach((b) => (b.onclick = close));
  node.addEventListener("mousedown", (e) => { if (e.target === node) close(); });
  document.addEventListener("keydown", function onEsc(e) { if (e.key === "Escape") { close(); document.removeEventListener("keydown", onEsc); } });

  const dz = node.querySelector("#dropzone");
  const input = node.querySelector("#readmeFile");
  const pick = (f) => { file = f; dz.textContent = `Selected: ${f.name} (${Math.ceil(f.size / 1024)} KB)`; };
  dz.onclick = () => input.click();
  input.onchange = () => input.files[0] && pick(input.files[0]);
  dz.ondragover = (e) => { e.preventDefault(); dz.classList.add("over"); };
  dz.ondragleave = () => dz.classList.remove("over");
  dz.ondrop = (e) => { e.preventDefault(); dz.classList.remove("over"); if (e.dataTransfer.files[0]) pick(e.dataTransfer.files[0]); };

  form.onsubmit = async (e) => {
    e.preventDefault();
    err.textContent = "";
    const btn = node.querySelector("#createBtn");
    btn.disabled = true;
    try {
      let p;
      if (current === "git") {
        p = await api("/api/projects/git", { json: { url: node.querySelector("#gitUrl").value } });
      } else {
        const fd = new FormData();
        if (file) fd.append("file", file);
        fd.append("text", node.querySelector("#readmeText").value);
        p = await api("/api/projects/readme", { method: "POST", body: fd });
      }
      close();
      state.projects.unshift(p);
      state.project = null;
      go(p.id, "overview");
    } catch (ex) {
      err.textContent = ex.message;
      btn.disabled = false;
    }
  };
  setMode(mode);
}

// ------------------------------------------------------------------ boot

async function checkModel() {
  const el = $("llmStatus");
  try {
    const { llm } = await api("/api/health");
    el.innerHTML = llm.ok
      ? `<span class="dot ready" style="display:inline-block;margin-right:6px"></span>${esc(llm.model)}`
      : `<span class="dot error" style="display:inline-block;margin-right:6px"></span><span title="${esc(llm.error || "")}">Model ${esc(llm.model)} unavailable</span>`;
  } catch { el.textContent = "Model status unknown"; }
}

async function boot() {
  $("newProjectBtn").onclick = () => openNewProject("git");
  $("drawerClose").onclick = closeDrawer;
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
  initLevel();
  checkModel();
  await loadProjects();
  window.addEventListener("hashchange", route);
  await route();
  const mode = new URLSearchParams(location.search).get("new");
  if (mode) { history.replaceState(null, "", "/app" + location.hash); openNewProject(mode); }
}

boot();
