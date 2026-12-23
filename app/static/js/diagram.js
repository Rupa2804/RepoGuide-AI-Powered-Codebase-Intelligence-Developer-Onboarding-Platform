// Mermaid rendering with pan/zoom and clickable nodes.
import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.esm.min.mjs";
import { esc, h } from "./render.js";

mermaid.initialize({
  startOnLoad: false,
  securityLevel: "strict",
  theme: "base",
  themeVariables: {
    fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif',
    fontSize: "15px",
    primaryColor: "#ffffff",
    primaryBorderColor: "#a1a1aa",
    primaryTextColor: "#171717",
    lineColor: "#a1a1aa",
    clusterBkg: "#fafafa",
    clusterBorder: "#d4d4d8",
    edgeLabelBackground: "#ffffff",
    tertiaryColor: "#fafafa",
  },
  flowchart: { curve: "basis", htmlLabels: true, padding: 16, nodeSpacing: 48, rankSpacing: 72, diagramPadding: 24, useMaxWidth: false },
});

let counter = 0;

export const PALETTE = {
  frontend: ["#dbeafe", "#3b82f6", "Frontend"], backend: ["#dcfce7", "#22c55e", "Backend"],
  api: ["#d1fae5", "#10b981", "API"], database: ["#fef3c7", "#f59e0b", "Database"],
  storage: ["#ffedd5", "#f97316", "Storage"], ai: ["#fce7f3", "#ec4899", "AI / focus"],
  external: ["#f3f4f6", "#6b7280", "External"], worker: ["#e0e7ff", "#6366f1", "Worker"],
  config: ["#f5f5f4", "#a8a29e", "Config / docs"], cli: ["#ecfccb", "#84cc16", "Entry point"],
  library: ["#cffafe", "#06b6d4", "Library"], test: ["#fee2e2", "#ef4444", "Tests"], infra: ["#ede9fe", "#8b5cf6", "Infra"],
};

function nodeKey(el, keys) {
  if (el.dataset && el.dataset.id && keys.has(el.dataset.id)) return el.dataset.id;
  const m = (el.id || "").match(/flowchart-(.+)-\d+$/);
  return m && keys.has(m[1]) ? m[1] : null;
}

/**
 * Render `code` into `wrap` (position:relative). `nodes` maps mermaid ids to
 * {label, path, url, description, type}. `actions(meta)` returns [{label, run}] for the popover.
 */
export async function renderDiagram(wrap, code, nodes, actions) {
  wrap.innerHTML = "";
  const canvas = h(`<div class="diagram-canvas"></div>`);
  wrap.appendChild(canvas);
  let svgText;
  try {
    ({ svg: svgText } = await mermaid.render(`rg-diagram-${++counter}`, code));
  } catch (e) {
    wrap.innerHTML = `<div class="center-msg"><b>Could not render this diagram.</b><span>${esc(e.message || e)}</span></div>`;
    return null;
  }
  canvas.innerHTML = svgText;
  const svg = canvas.querySelector("svg");
  svg.removeAttribute("style");
  svg.setAttribute("width", "100%");
  svg.setAttribute("height", "100%");
  const pz = svgPanZoom(svg, { zoomEnabled: true, controlIconsEnabled: false, fit: true, center: true, minZoom: 0.2, maxZoom: 12, zoomScaleSensitivity: 0.35 });

  const zoom = h(`<div class="zoom"><button title="Zoom in">+</button><button title="Zoom out">−</button><button title="Fit to screen">⤢</button></div>`);
  const [zin, zout, zfit] = zoom.querySelectorAll("button");
  zin.onclick = () => pz.zoomIn();
  zout.onclick = () => pz.zoomOut();
  zfit.onclick = () => { pz.resetZoom(); pz.fit(); pz.center(); };
  wrap.appendChild(zoom);

  // Legend of the node types actually used
  const used = new Set(Object.values(nodes).map((n) => n.type).filter((t) => PALETTE[t]));
  if (used.size) {
    const legend = h(`<div class="legend"></div>`);
    for (const t of used) {
      const [fill, stroke, name] = PALETTE[t];
      legend.appendChild(h(`<span><i style="background:${fill};border-color:${stroke}"></i>${name}</span>`));
    }
    wrap.appendChild(legend);
  }

  // Clickable nodes with an action popover
  const keys = new Set(Object.keys(nodes));
  let pop = null;
  const closePop = () => { pop?.remove(); pop = null; };
  let downAt = null;
  svg.addEventListener("mousedown", (e) => { downAt = [e.clientX, e.clientY]; });
  svg.querySelectorAll("g.node").forEach((el) => {
    const key = nodeKey(el, keys);
    if (!key) return;
    el.addEventListener("click", (ev) => {
      if (downAt && Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 5) return; // was a drag
      ev.stopPropagation();
      closePop();
      const meta = nodes[key];
      const r = wrap.getBoundingClientRect();
      pop = h(`<div class="popover">
          <h4>${esc(meta.label)}</h4>
          ${meta.path ? `<div class="mono small muted">${esc(meta.path)}</div>` : `<div class="small muted">No file in the repository (external or conceptual)</div>`}
          ${meta.description ? `<p class="small" style="margin:8px 0 0">${esc(meta.description)}</p>` : ""}
          <div class="actions"></div></div>`);
      const box = pop.querySelector(".actions");
      for (const a of actions(meta)) {
        const b = h(`<button class="btn sm">${esc(a.label)}</button>`);
        b.onclick = () => { closePop(); a.run(); };
        box.appendChild(b);
      }
      pop.style.left = Math.min(ev.clientX - r.left + 12, r.width - 316) + "px";
      pop.style.top = Math.min(ev.clientY - r.top + 12, r.height - 180) + "px";
      wrap.appendChild(pop);
    });
  });
  svg.addEventListener("click", closePop);
  const ro = new ResizeObserver(() => { pz.resize(); pz.fit(); pz.center(); });
  ro.observe(wrap);
  return { svg, pz, svgText };
}

export function downloadSvg(svgText, name) {
  const blob = new Blob([svgText], { type: "image/svg+xml" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${name.replace(/[^\w.-]+/g, "_")}.svg`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
