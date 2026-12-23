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
  try {
    state.projects = await api("/api/projects");
  } catch (e) {
    state.projects = [];
    if (!/^Database unavailable/.test(e.message)) throw e;
    showDbBanner(e.message.replace(/^Database unavailable:\s*/, ""));
    const retry = async () => {
      const { db } = await api("/api/health").catch(() => ({}));
      if (db?.ok) location.reload(); else setTimeout(retry, 10000);
    };
    setTimeout(retry, 10000);
  }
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

  function submit() {
    const text = ta.value.trim();
    if (!text || state.streaming) return;
    ta.value = ""; ta.style.height = "auto";
    return sendMessage(text);
  }

  /** Send a question. With replaceFrom (a user message id), that message and everything after it are replaced. */
  async function sendMessage(text, replaceFrom = null, fromNode = null) {
    if (state.streaming) return;
    if (!state.chatId) {
      const chat = await api(`/api/projects/${p.id}/chats`, { method: "POST" });
      state.chatId = chat.id;
      state.chats[p.id] = [chat, ...(state.chats[p.id] || [])];
      history.replaceState(null, "", `#/p/${p.id}/chat/${chat.id}`);
      inner.innerHTML = "";
    }
    const wasFirst = !!fromNode && !fromNode.previousElementSibling;
    if (fromNode) {  // drop the edited message and the answers after it
      while (fromNode.nextSibling) fromNode.nextSibling.remove();
      fromNode.remove();
    }
    const userNode = messageEl({ role: "user", content: text });
    inner.appendChild(userNode);
    const { node, body, stage } = assistantShell();
    inner.appendChild(node);
    scrollBottom(el);

    const ctrl = new AbortController();
    state.streaming = ctrl;
    el.classList.add("is-streaming");
    send.textContent = "Stop";
    let buf = "", last = 0, impactCard = null;
    const payload = { content: text, level: state.level };
    if (replaceFrom != null) payload.replace_from = replaceFrom;
    try {
      await stream(`/api/chats/${state.chatId}/messages`, payload, (ev) => {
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
          if (ev.user_message_id) userNode.dataset.id = ev.user_message_id;
          node._raw = ev.content;
          node.appendChild(msgActions());
        } else if (ev.type === "error") {
          stage.remove();
          if (buf) {  // keep the part already written; the server saved it marked as interrupted
            body.innerHTML = "";
            body.appendChild(md(buf));
            body.appendChild(h(`<div class="warning">This answer was interrupted and was not checked against the codebase. ${esc(ev.message)}</div>`));
          } else body.innerHTML = `<p class="err">${esc(ev.message)}</p>`;
        }
      }, ctrl.signal);
    } catch (e) {
      if (e.name !== "AbortError") body.innerHTML = `<p class="err">${esc(e.message)}</p>`;
      else { stage.remove(); body.appendChild(h(`<p class="muted small">Stopped.</p>`)); }
    } finally {
      state.streaming = null;
      el.classList.remove("is-streaming");
      send.textContent = "Send";
      const c = (state.chats[p.id] || []).find((x) => x.id === state.chatId);
      if (c && (c.title === "New chat" || wasFirst)) {
        c.title = text.split("\n")[0].slice(0, 80);
      }
      if (!userNode.dataset.id) await syncIds();
      renderSidebar();
      scrollBottom(el, true);
    }
  }

  /** After a stopped or failed answer, read message ids back from the server so edit keeps working. */
  async function syncIds() {
    try {
      const chat = await api(`/api/chats/${state.chatId}`);
      const users = chat.messages.filter((m) => m.role === "user");
      const nodes = [...inner.querySelectorAll(".msg.user")];
      nodes.forEach((n, i) => { if (users[i]) n.dataset.id = users[i].id; });
    } catch { /* edit stays unavailable for that message */ }
  }

  // copy / edit on user messages (delegated, so restored and new messages behave the same)
  inner.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-act]");
    if (!btn) return;
    const msg = btn.closest(".msg");
    if (btn.dataset.act === "copy") copyText(msg._raw ?? "", btn);
    if (btn.dataset.act === "edit") startEdit(msg);
  });

  function startEdit(msg) {
    if (state.streaming || msg.classList.contains("editing")) return;
    if (!msg.dataset.id) return toast("This message can't be edited yet. Reload the chat and try again.");
    msg.classList.add("editing");
    const editor = h(`<div class="edit-box"><textarea rows="2"></textarea>
        <div class="edit-actions"><button class="btn sm cancel">Cancel</button><button class="btn primary sm save">Save & send</button></div></div>`);
    const eta = editor.querySelector("textarea");
    eta.value = msg._raw;
    msg.appendChild(editor);
    const grow = () => { eta.style.height = "auto"; eta.style.height = Math.min(eta.scrollHeight, 320) + "px"; };
    eta.addEventListener("input", grow);
    grow();
    eta.focus();
    eta.setSelectionRange(eta.value.length, eta.value.length);
    const close = () => { editor.remove(); msg.classList.remove("editing"); };
    const save = () => {
      const text = eta.value.trim();
      if (!text || state.streaming) return;
      if (text === msg._raw) return close();
      sendMessage(text, Number(msg.dataset.id), msg);
    };
    editor.querySelector(".cancel").onclick = close;
    editor.querySelector(".save").onclick = save;
    eta.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); }
    });
  }
}

async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {  // clipboard API needs a secure context; fall back for plain http on a LAN address
    const t = document.createElement("textarea");
    t.value = text; t.style.position = "fixed"; t.style.opacity = "0";
    document.body.appendChild(t); t.select(); document.execCommand("copy"); t.remove();
  }
  btn.innerHTML = ACT_ICONS.check;
  btn.dataset.tip = "Copied";
  btn.setAttribute("aria-label", "Copied");
  setTimeout(() => { btn.innerHTML = ACT_ICONS.copy; btn.dataset.tip = "Copy"; btn.setAttribute("aria-label", "Copy"); }, 1500);
}

// drawn here, not looked up, so the buttons can never render as empty boxes
const svg = (d) => `<svg class="act-ico" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
const ACT_ICONS = {
  copy: svg('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M15 9V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3"/>'),
  edit: svg('<path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-4-4L4 16Z"/><path d="m13.5 6.5 4 4"/>'),
  check: svg('<path d="M20 6 9 17l-5-5"/>'),
};

/** Copy (and for user messages, edit) controls shown under a message. */
function msgActions(editable = false) {
  return h(`<div class="msg-actions">
      <button type="button" class="act-btn" data-act="copy" data-tip="Copy" aria-label="Copy">${ACT_ICONS.copy}</button>
      ${editable ? `<button type="button" class="act-btn" data-act="edit" data-tip="Edit message" aria-label="Edit message">${ACT_ICONS.edit}</button>` : ""}</div>`);
}

function assistantShell() {
  const node = h(`<div class="msg assistant"><div class="who">RepoGuide</div><div class="answer"></div>
      <div class="stage"><span class="spinner"></span> Searching the codebase…</div></div>`);
  return { node, body: node.querySelector(".answer"), stage: node.querySelector(".stage") };
}

function messageEl(m) {
  if (m.role === "user") {
    const node = h(`<div class="msg user"><div class="bubble">${esc(m.content)}</div></div>`);
    node._raw = m.content;
    if (m.id != null) node.dataset.id = m.id;
    node.appendChild(msgActions(true));
    return node;
  }
  const node = h(`<div class="msg assistant"><div class="who">RepoGuide</div><div class="answer"></div></div>`);
  node._raw = m.content;
  renderAnswer(node.querySelector(".answer"), { content: m.content, citations: m.citations || [] }, state.project.id);
  node.appendChild(msgActions());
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
    const { llm, db } = await api("/api/health");
    showDbBanner(db && !db.ok ? db.error : "");
    el.innerHTML = llm.ok
      ? `<span class="dot ready" style="display:inline-block;margin-right:6px"></span>${esc(llm.model)}`
      : `<span class="dot error" style="display:inline-block;margin-right:6px"></span><span title="${esc(llm.error || "")}">Model ${esc(llm.model)} unavailable</span>`;
  } catch { el.textContent = "Model status unknown"; }
}

function showDbBanner(error) {
  let b = document.getElementById("dbBanner");
  if (!error) { b?.remove(); return; }
  if (!b) {
    b = h(`<div id="dbBanner" class="warning" style="margin:12px 24px 0"></div>`);
    $("view").before(b);
  }
  b.textContent = `Database unavailable: ${error} RepoGuide reconnects automatically once it is fixed.`;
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
