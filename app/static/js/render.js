// Rendering helpers: markdown, citation chips, warnings, source drawer, toasts.
import { api } from "./api.js";

export const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export function h(html) {
  const t = document.createElement("template");
  t.innerHTML = html.trim();
  return t.content.firstElementChild;
}

// Line icons (lucide geometry), drawn at 16px with a 1.5 stroke by the .ico class.
const ICONS = {
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  plus: '<path d="M5 12h14M12 5v14"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  message: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  edit: '<path d="M12 20h9"/><path d="M16.4 3.6a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4Z"/>',
  external: '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
};
export const icon = (name) => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

marked.setOptions({ gfm: true, breaks: false });

export function md(text) {
  const html = DOMPurify.sanitize(marked.parse(text || ""));
  const el = document.createElement("div");
  el.className = "md";
  el.innerHTML = html;
  el.querySelectorAll("pre code").forEach((c) => {
    try { hljs.highlightElement(c); } catch { /* unknown language */ }
  });
  el.querySelectorAll("a[href]").forEach((a) => { a.target = "_blank"; a.rel = "noopener"; });
  return el;
}

/** Replace [n] markers in text nodes (outside code) with clickable citation chips. */
export function citify(root, citations, onOpen) {
  const byN = new Map((citations || []).map((c) => [c.n, c]));
  if (!byN.size) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement.closest("code, pre") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const nodes = [];
  while (walker.nextNode()) if (/\[\d+\]/.test(walker.currentNode.nodeValue)) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const frag = document.createDocumentFragment();
    const parts = node.nodeValue.split(/(\[\d+\])/);
    for (const part of parts) {
      const m = part.match(/^\[(\d+)\]$/);
      const c = m && byN.get(Number(m[1]));
      if (c) {
        const b = document.createElement("button");
        b.className = "cite";
        b.textContent = c.n;
        b.title = `${c.path}:${c.start}-${c.end}`;
        b.onclick = () => onOpen(c);
        frag.appendChild(b);
      } else if (part) frag.appendChild(document.createTextNode(part));
    }
    node.replaceWith(frag);
  }
}

/** Full rendering of a grounded answer: markdown + citations + warnings + source chips. */
export function renderAnswer(container, { content, citations = [], warnings = [] }, projectId) {
  container.innerHTML = "";
  const body = md(content);
  const open = (c) => openSource(projectId, c.path, c.start, c.end, c.url);
  citify(body, citations, open);
  container.appendChild(body);
  if (warnings.length) {
    const w = h(`<div class="warnings"></div>`);
    for (const text of warnings) {
      const div = h(`<div class="warning"></div>`);
      div.appendChild(md(text).firstElementChild || document.createTextNode(text));
      w.appendChild(div);
    }
    container.appendChild(w);
  }
  if (citations.length) {
    const s = h(`<div class="sources"><span class="label">Sources</span></div>`);
    for (const c of citations) {
      const chip = h(`<button class="src-chip"><b>${c.n}</b>${esc(c.path)}:${c.start}-${c.end}</button>`);
      chip.onclick = () => open(c);
      s.appendChild(chip);
    }
    container.appendChild(s);
  }
}

// ---------------------------------------------------------------- drawer

const drawer = () => document.getElementById("drawer");

export async function openSource(projectId, path, start = 1, end = 0, url = null) {
  const d = drawer();
  document.getElementById("drawerPath").textContent = `${path}${start ? `:${start}${end && end !== start ? "-" + end : ""}` : ""}`;
  const code = document.getElementById("drawerCode");
  code.innerHTML = `<div class="center-msg" style="position:static;padding:40px"><span class="spinner"></span></div>`;
  d.classList.add("open");
  d.setAttribute("aria-hidden", "false");
  try {
    const from = Math.max(1, start - 20);
    const f = await api(`/api/projects/${projectId}/file?path=${encodeURIComponent(path)}&start=${from}&end=${end ? end + 20 : 0}`);
    const ext = document.getElementById("drawerExternal");
    const link = url || f.url;
    ext.classList.toggle("hidden", !link);
    if (link) ext.href = link;
    const rows = f.text.split("\n").map((line, i) => {
      const ln = f.start + i;
      const hl = start && end && ln >= start && ln <= end;
      return `<tr class="${hl ? "hl" : ""}" id="L${ln}"><td class="ln">${ln}</td><td class="src">${esc(line) || " "}</td></tr>`;
    });
    code.innerHTML = `<table>${rows.join("")}</table>`;
    const target = code.querySelector(`#L${start}`);
    if (target) target.scrollIntoView({ block: "center" });
  } catch (e) {
    code.innerHTML = `<p class="err" style="padding:16px">${esc(e.message)}</p>`;
  }
}

export function closeDrawer() {
  drawer().classList.remove("open");
  drawer().setAttribute("aria-hidden", "true");
}

export function toast(msg, ms = 2600) {
  const t = h(`<div class="toast">${esc(msg)}</div>`);
  document.body.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

export function relDays(iso) {
  const ms = new Date(iso) - Date.now();
  const d = Math.round(ms / 86400000);
  if (d >= 1) return `expires in ${d} day${d > 1 ? "s" : ""}`;
  const hrs = Math.max(0, Math.round(ms / 3600000));
  return `expires in ${hrs}h`;
}
