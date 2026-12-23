"""Architecture + dependency diagrams rendered as Mermaid flowcharts.

Style follows the gitdiagram approach: a top-down flowchart, components grouped
in subgraphs, colour-coded by role, with every node clickable to its source.

The LLM never writes Mermaid. It returns a JSON spec; we validate every
path against the repository and render the Mermaid here, so the syntax is always
valid and the diagram cannot link to files that do not exist.
"""
import posixpath
import re
from collections import Counter, defaultdict

from app import prompts
from app.models import Project
from app.services import depgraph, llm
from app.services.agent import file_tree, project_facts, readme_chunks, source_url
from app.services.index import RepoIndex, get_index

# role -> (fill, stroke, text)  pastel palette
PALETTE = {
    "frontend": ("#dbeafe", "#3b82f6", "#1e3a8a"),
    "backend": ("#dcfce7", "#22c55e", "#14532d"),
    "api": ("#d1fae5", "#10b981", "#064e3b"),
    "database": ("#fef3c7", "#f59e0b", "#78350f"),
    "storage": ("#ffedd5", "#f97316", "#7c2d12"),
    "ai": ("#fce7f3", "#ec4899", "#831843"),
    "external": ("#f3f4f6", "#6b7280", "#111827"),
    "worker": ("#e0e7ff", "#6366f1", "#312e81"),
    "config": ("#f5f5f4", "#a8a29e", "#292524"),
    "cli": ("#ecfccb", "#84cc16", "#365314"),
    "library": ("#cffafe", "#06b6d4", "#164e63"),
    "test": ("#fee2e2", "#ef4444", "#7f1d1d"),
    "infra": ("#ede9fe", "#8b5cf6", "#4c1d95"),
}
SHAPES = {
    "database": ('[("', '")]'), "storage": ('[("', '")]'), "external": ('(["', '"])'),
    "ai": ('{{"', '"}}'), "worker": ('[["', '"]]'), "cli": ('(["', '"])'),
    "config": ('[/"', '"/]'), "frontend": ('("', '")'),
}


def _obj(props: dict) -> dict:
    """Strict-mode object: every property required, nothing extra."""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_S = {"type": "string"}
# Compatible with strict structured outputs (Groq GPT-OSS) and Ollama's `format`.
# Item counts are enforced in code (truncation), not in the schema.
DIAGRAM_SCHEMA = _obj({
    "title": _S,
    "groups": {"type": "array", "items": _obj({"id": _S, "label": _S})},
    "nodes": {"type": "array", "items": _obj({
        "id": _S, "label": _S, "group": _S, "type": {"type": "string", "enum": list(PALETTE)},
        "path": _S, "description": _S})},
    "edges": {"type": "array", "items": _obj({"from": _S, "to": _S, "label": _S})},
})


def _id(raw: str, used: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_]", "_", raw)[:40] or "n"
    if base[0].isdigit():
        base = "n" + base
    # avoid mermaid reserved words
    if base.lower() in {"end", "graph", "subgraph", "click", "style", "class", "classdef", "flowchart", "default"}:
        base += "_"
    i, out = 1, base
    while out in used:
        i += 1
        out = f"{base}_{i}"
    used.add(out)
    return out


def _label(text: str, limit: int = 48) -> str:
    text = re.sub(r"\s+", " ", str(text)).strip()[:limit]
    # entity-encode characters Mermaid would treat as markup (`__init__` would turn bold)
    for ch, ent in (('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"), ("_", "#95;"), ("*", "#42;"), ("`", "#96;")):
        text = text.replace(ch, ent)
    return text or " "


def render_mermaid(spec: dict) -> tuple[str, dict]:
    """spec: {groups, nodes, edges} with validated node.path / node.url. Returns (mermaid, node_meta)."""
    used: set[str] = set()
    idmap, meta = {}, {}
    out = ["flowchart TD"]
    groups = {g["id"]: g for g in spec.get("groups", [])}
    by_group: dict[str, list[dict]] = defaultdict(list)
    for n in spec["nodes"]:
        idmap[n["id"]] = _id(n["id"], used)
        by_group[n.get("group") if n.get("group") in groups else ""].append(n)

    def node_line(n: dict, indent: str) -> str:
        l, r = SHAPES.get(n.get("type"), ('["', '"]'))
        return f"{indent}{idmap[n['id']]}{l}{_label(n['label'])}{r}"

    for gid, nodes in by_group.items():
        if gid:
            out.append(f'    subgraph {_id("sg_" + gid, used)}["{_label(groups[gid]["label"], 40)}"]')
            out.extend(node_line(n, "        ") for n in nodes)
            out.append("    end")
        else:
            out.extend(node_line(n, "    ") for n in nodes)

    for e in spec.get("edges", []):
        a, b = idmap.get(e.get("from")), idmap.get(e.get("to"))
        if a and b and a != b:
            lab = _label(e.get("label", ""), 28).strip()
            out.append(f'    {a} -->|"{lab}"| {b}' if lab else f"    {a} --> {b}")

    types = Counter(n.get("type") for n in spec["nodes"])
    for t in types:
        if t in PALETTE:
            fill, stroke, color = PALETTE[t]
            out.append(f"    classDef {t} fill:{fill},stroke:{stroke},color:{color},stroke-width:2px")
    for n in spec["nodes"]:
        if n.get("type") in PALETTE:
            out.append(f"    class {idmap[n['id']]} {n['type']}")
        meta[idmap[n["id"]]] = {"label": n["label"], "path": n.get("path") or "", "url": n.get("url"),
                                "description": n.get("description", ""), "type": n.get("type", ""),
                                "kind": n.get("kind", "file" if n.get("path") else "")}
    return "\n".join(out), meta


# ------------------------------------------------------------ architecture

def _valid_path(idx: RepoIndex, path: str) -> str:
    path = (path or "").strip().strip("/").lstrip("./")
    if not path:
        return ""
    if path in idx.files:
        return path
    if any(p.startswith(path + "/") for p in idx.files):
        return path
    # model sometimes drops leading dirs: accept a unique suffix match
    hits = [p for p in idx.files if p.endswith("/" + path)]
    return hits[0] if len(hits) == 1 else ""


def _tree_url(project: Project, idx: RepoIndex, path: str) -> str | None:
    if not path:
        return None
    url = source_url(project, path)
    if url and path not in idx.files:
        url = url.replace("/blob/", "/tree/", 1)
    return url


def static_architecture(project: Project, idx: RepoIndex) -> dict:
    """Deterministic fallback: top-level directories + directory-level import edges."""
    graph = project.dep_graph or {}

    def top(p: str) -> str:
        parts = p.split("/")
        if len(parts) > 2 and parts[0] in {"src", "lib", "app", "packages", "apps", "pkg", "internal", "cmd"}:
            return "/".join(parts[:2])
        return parts[0] if len(parts) > 1 else "(root)"

    counts = Counter(top(p) for p in idx.files)
    keep = [d for d, _ in counts.most_common(14)]
    nodes = []
    for d in keep:
        files = [p for p in idx.files if top(p) == d]
        langs = Counter(idx.files[p]["language"] for p in files).most_common(1)
        low = d.lower()
        typ = ("test" if "test" in low else "frontend" if any(k in low for k in ("web", "ui", "client", "frontend", "components", "pages", "static", "templates"))
               else "config" if any(k in low for k in ("config", "docs", ".github", "scripts")) else
               "database" if any(k in low for k in ("db", "model", "migration", "schema")) else "backend")
        path = "" if d == "(root)" else d
        nodes.append({"id": d, "label": f"{d} ({len(files)} files, {langs[0][0] if langs else ''})", "type": typ,
                      "path": path, "url": _tree_url(project, idx, path), "group": "", "description": ""})
    edges = Counter()
    for a, b in graph.get("edges", []):
        ta, tb = top(a), top(b)
        if ta != tb and ta in keep and tb in keep:
            edges[(ta, tb)] += 1
    spec = {"groups": [], "nodes": nodes,
            "edges": [{"from": a, "to": b, "label": f"imports ({n})"} for (a, b), n in edges.most_common(30)]}
    mermaid, meta = render_mermaid(spec)
    return {"mermaid": mermaid, "nodes": meta, "source": "static", "title": f"{project.name}: directory structure"}


def ai_architecture(project: Project) -> dict:
    idx = get_index(project.id)
    if project.kind != "git":
        raise ValueError("Architecture diagrams need a git repository.")
    graph = project.dep_graph or {}
    central = sorted(depgraph.centrality(graph).items(), key=lambda kv: -kv[1])[:15]
    entries = (project.stats or {}).get("entry_points", [])[:3]
    heads = []
    for p in entries:
        heads.append(f"--- {p} (first 40 lines)\n" + idx.file_lines(p, 1, 40))
    readme = readme_chunks(idx, 2500)
    context = "\n\n".join([
        project_facts(project, idx),
        "FILE TREE:\n" + file_tree(idx, 260),
        "MOST-IMPORTED FILES: " + ", ".join(p for p, _ in central),
        "README EXCERPT:\n" + (readme[0].text if readme else "(no README)"),
        "ENTRY POINTS:\n" + "\n\n".join(heads),
    ])
    spec = llm.chat_json([{"role": "system", "content": prompts.DIAGRAM_SYSTEM},
                          {"role": "user", "content": context}], schema=DIAGRAM_SCHEMA)
    nodes, seen = [], set()
    for n in spec.get("nodes", [])[:24]:
        if not isinstance(n, dict) or not n.get("id") or not n.get("label") or n["id"] in seen:
            continue
        seen.add(n["id"])
        path = _valid_path(idx, str(n.get("path", "")))
        typ = n.get("type") if n.get("type") in PALETTE else "backend"
        nodes.append({"id": str(n["id"]), "label": str(n["label"]), "group": str(n.get("group", "")), "type": typ,
                      "path": path, "url": _tree_url(project, idx, path), "description": str(n.get("description", ""))[:200]})
    if len(nodes) < 3:
        return static_architecture(project, idx)
    ids = {n["id"] for n in nodes}
    edges = [e for e in spec.get("edges", []) if isinstance(e, dict) and e.get("from") in ids and e.get("to") in ids]
    groups = [g for g in spec.get("groups", []) if isinstance(g, dict) and g.get("id") and g.get("label")]
    mermaid, meta = render_mermaid({"groups": groups, "nodes": nodes, "edges": edges})
    linked = sum(1 for n in nodes if n["path"])
    return {"mermaid": mermaid, "nodes": meta, "source": "ai", "title": spec.get("title") or project.name,
            "verified_links": f"{linked}/{len(nodes)}"}


# ------------------------------------------------------------ dependency graph
#
# gitdiagram-style and readable: collapse files into modules (folders), group them,
# colour them by role, label edges with how many imports they stand for, and hide
# edges that are already implied by a longer path (transitive reduction). Clicking a
# module drills into its files; clicking a file shows only its own imports. Tests
# import nearly everything, so they are hidden unless asked for.

_TEST_RX = re.compile(r"(^|/)(tests?|spec|specs|__tests__|testing)(/|$)|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$|(^|/)conftest\.py$", re.I)
_FRONT_LANGS = {"JavaScript", "TypeScript", "Vue", "Svelte", "HTML", "CSS", "SCSS"}
_ROLE_RULES = [
    ("api", r"(^|/)(api|apis|routes?|routers?|handlers?|controllers?|endpoints?|views?|resolvers?|graphql|rest)(/|\.|$)"),
    ("database", r"(^|/)(db|database|migrations?|sql|dao)(/|\.|$)"),
    ("worker", r"(^|/)(workers?|jobs?|tasks?|queues?|celery|cron|schedulers?)(/|\.|$)"),
    ("config", r"(^|/)(config|configs|settings|conf|env)(/|\.|$)"),
    ("frontend", r"(^|/)(components?|pages|ui|static|templates|web|client|frontend|public|styles|hooks)(/|$)"),
    ("library", r"(^|/)(utils?|helpers?|lib|libs|common|shared|core|internal|pkg|tools)(/|\.|$)"),
    ("ai", r"(^|/)(ai|llm|ml|agents?|prompts?|embeddings?)(/|\.|$)"),
]
MAX_MODULES = 14
MAX_FILES = 22
MAX_EDGES = 60
OTHER = "(other)"


def _cap(edges: dict, limit: int = MAX_EDGES) -> tuple[dict, int]:
    """Keep the strongest links so the drawing stays readable. Returns (kept, number left out)."""
    if len(edges) <= limit:
        return edges, 0
    kept = dict(sorted(edges.items(), key=lambda kv: -kv[1])[:limit])
    return kept, len(edges) - limit


def _cap_note(capped: int, shown: int) -> str:
    return f" · showing the {shown} strongest links ({capped} weaker ones left out)" if capped else ""


def is_test(path: str) -> bool:
    return bool(_TEST_RX.search(path))


def _role(path: str, lang: str, entry: set[str]) -> str:
    if path in entry:
        return "cli"
    if is_test(path):
        return "test"
    low = path.lower()
    for role, rx in _ROLE_RULES:
        if re.search(rx, low):
            return role
    return "frontend" if lang in _FRONT_LANGS else "backend"


def _reduce(edges: dict[tuple[str, str], int]) -> tuple[dict[tuple[str, str], int], int]:
    """Drop edges whose endpoints stay connected through another path. Weakest edges go first, and each check runs
    on the graph as already reduced, so reachability is preserved even with import cycles."""
    adj: dict[str, set[str]] = defaultdict(set)
    for a, b in edges:
        adj[a].add(b)
    kept = dict(edges)

    def reachable(src: str, dst: str) -> bool:
        stack, seen = [src], {src}
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if cur == src and nxt == dst:
                    continue  # skip the edge under test
                if nxt == dst:
                    return True
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    for (a, b), _ in sorted(edges.items(), key=lambda kv: kv[1]):
        if reachable(a, b):
            adj[a].discard(b)
            del kept[(a, b)]
    return kept, len(edges) - len(kept)


def _common_root(paths: list[str]) -> str:
    dirs = [p.split("/")[:-1] for p in paths]
    if not dirs:
        return ""
    root = []
    for parts in zip(*dirs):
        if len(set(parts)) != 1:
            break
        root.append(parts[0])
    return "/".join(root)


def _modules(files: list[str]) -> tuple[dict[str, str], str]:
    """Map each file to a module (folder) so there are at most MAX_MODULES of them. Returns (file->module, root)."""
    root = _common_root(files)
    cut = len(root) + 1 if root else 0
    rels = {f: f[cut:] for f in files}
    depth = max((r.count("/") for r in rels.values()), default=0)
    best = {f: root for f in files}
    for d in range(depth, 0, -1):
        mapping = {}
        for f, r in rels.items():
            parts = r.split("/")[:-1][:d]
            mapping[f] = "/".join(filter(None, [root, *parts])) if parts else root
        best = mapping
        if len(set(mapping.values())) <= MAX_MODULES:
            break
    return best, root


def _mod_label(mod: str, root: str) -> str:
    if mod == root:
        return (root.split("/")[-1] + " (top level)") if root else "top level"
    return mod[len(root) + 1:] if root and mod.startswith(root + "/") else mod


def _lines(idx: RepoIndex, path: str) -> int:
    f = idx.files.get(path)
    return f["content"].count("\n") + 1 if f else 0


def dependency_diagram(project: Project, focus: str | None = None, include_tests: bool = False, all_links: bool = False,
                       limit: int = 60) -> dict:
    idx = get_index(project.id)
    graph = project.dep_graph or {}
    reduce = (lambda w: (dict(w), 0)) if all_links else _reduce
    all_edges = [(a, b) for a, b in graph.get("edges", []) if a != b]
    focus = (focus or "").strip().strip("/")
    entry = set((project.stats or {}).get("entry_points", []))
    hidden_tests = 0
    if not include_tests and not (focus and is_test(focus)):
        kept = [(a, b) for a, b in all_edges if not is_test(a) and not is_test(b)]
        hidden_tests = len({p for e in all_edges for p in e if is_test(p)})
        all_edges = kept
    base = {"external": graph.get("external", {}), "total_nodes": len(graph.get("nodes", [])),
            "total_edges": len(graph.get("edges", [])), "hidden_tests": hidden_tests}
    if not all_edges:
        return {**base, "mermaid": "", "nodes": {}, "empty": True}
    lang = lambda p: idx.files.get(p, {}).get("language", "")  # noqa: E731

    def file_node(p: str, group: str = "", typ: str | None = None) -> dict:
        return {"id": p, "label": posixpath.basename(p), "sub": f"{_lines(idx, p):,} lines", "group": group,
                "type": typ or _role(p, lang(p), entry), "path": p, "url": source_url(project, p),
                "description": f"{lang(p)} · {_lines(idx, p):,} lines"}

    def module_node(mod: str, label: str, count: int) -> dict:
        typ = _role(mod + "/", "", set())
        files_in = [p for p in idx.files if p.startswith(mod + "/") or (not mod and "/" not in p)]
        if typ == "backend" and files_in and sum(lang(p) in _FRONT_LANGS for p in files_in) > len(files_in) / 2:
            typ = "frontend"
        return {"id": "mod:" + mod, "label": label, "sub": f"{count} file{'s' if count != 1 else ''}", "group": "",
                "type": typ, "path": mod, "url": _tree_url(project, idx, mod), "kind": "module",
                "description": f"Folder · {count} connected file{'s' if count != 1 else ''}"}

    files = sorted({p for e in all_edges for p in e})

    # ---- focus on one file: who imports it (above) and what it imports (below)
    if focus and focus in idx.files:
        importers = sorted({a for a, b in all_edges if b == focus})[:limit // 2]
        deps = sorted({b for a, b in all_edges if a == focus})[:limit // 2]
        if not importers and not deps:
            return {**base, "mermaid": "", "nodes": {}, "empty": True, "summary": f"{focus} has no internal imports"}
        mutual = sorted(set(importers) & set(deps))
        only_in = [x for x in importers if x not in mutual]
        only_out = [x for x in deps if x not in mutual]
        nodes = [file_node(focus, typ="ai")]
        groups = {}
        for side, items in (("Imported by", only_in), ("Imports and is imported by", mutual), ("Imports", only_out)):
            if items:
                groups[side] = {"id": side, "label": f"{side} ({len(items)})"}
                nodes += [file_node(x, group=side) for x in items]
        edges = ([{"from": a, "to": focus, "label": ""} for a in only_in]
                 + [{"from": focus, "to": b, "label": "both ways"} for b in mutual]
                 + [{"from": focus, "to": b, "label": ""} for b in only_out])
        mermaid, meta = render_mermaid({"groups": list(groups.values()), "nodes": nodes, "edges": edges})
        return {**base, "mermaid": mermaid, "nodes": meta, "mode": "file", "focus": focus,
                "summary": f"{len(importers)} files import {posixpath.basename(focus)}, it imports {len(deps)}"}

    mod_of, root = _modules(files)
    modules = Counter(mod_of.values())

    # ---- drill into one module: its files, with neighbouring modules collapsed
    if focus and focus in modules:
        inside = [p for p in files if mod_of[p] == focus]
        cent = depgraph.centrality({"edges": all_edges})
        inside = sorted(inside, key=lambda p: -cent.get(p, 0))[:MAX_FILES]
        keep = set(inside)
        key = lambda p: p if p in keep else ("mod:" + mod_of[p])  # noqa: E731
        weights: Counter = Counter()
        for a, b in all_edges:
            if (a in keep or b in keep) and key(a) != key(b) and not (a not in keep and b not in keep):
                weights[(key(a), key(b))] += 1
        reduced, dropped = reduce(weights)
        reduced, capped = _cap(reduced)
        label = _mod_label(focus, root)
        nodes = [file_node(p, group="inside") for p in inside]
        outside = sorted({k for e in reduced for k in e if k.startswith("mod:")})
        nodes += [module_node(k[4:], _mod_label(k[4:], root), modules[k[4:]]) for k in outside]
        edges = [{"from": a, "to": b, "label": f"{n} imports" if n > 1 and (a.startswith("mod:") or b.startswith("mod:")) else ""}
                 for (a, b), n in reduced.items()]
        mermaid, meta = render_mermaid({"groups": [{"id": "inside", "label": label}], "nodes": nodes, "edges": edges})
        return {**base, "mermaid": mermaid, "nodes": meta, "mode": "module", "focus": focus,
                "summary": f"{len(inside)} files in {label}" + (f" · {dropped} implied links hidden" if dropped else "")
                           + _cap_note(capped, len(reduced))}

    # ---- overview: modules when the repo has structure, files when it is one package
    if len(modules) >= 3:
        folded = 0
        if len(modules) > MAX_MODULES:  # too many top-level folders: keep the most connected, group the rest
            link = Counter()
            for a, b in all_edges:
                if mod_of[a] != mod_of[b]:
                    link[mod_of[a]] += 1
                    link[mod_of[b]] += 1
            keep_mods = set(sorted(modules, key=lambda m: -(link[m] * 3 + modules[m]))[:MAX_MODULES - 1])
            folded = len(modules) - len(keep_mods)
            mod_of = {f: (m if m in keep_mods else OTHER) for f, m in mod_of.items()}
            modules = Counter(mod_of.values())
        weights = Counter()
        for a, b in all_edges:
            if mod_of[a] != mod_of[b]:
                weights[("mod:" + mod_of[a], "mod:" + mod_of[b])] += 1
        total_links = len(weights)
        reduced, dropped = reduce(weights)
        reduced, capped = _cap(reduced)
        tops = Counter((m[len(root) + 1:] if root and m.startswith(root + "/") else m).split("/")[0] for m in modules if m != root)
        nodes = []
        groups = {}
        for mod, count in sorted(modules.items()):
            if mod == OTHER:
                nodes.append({"id": "mod:" + OTHER, "label": f"{folded} smaller folders", "group": "", "type": "external",
                              "path": "", "url": None, "kind": "other",
                              "description": f"{folded} folders with few links ({count} files), grouped to keep the graph "
                                             "readable. Type a folder name in Focus to open one."})
                continue
            rel = mod[len(root) + 1:] if root and mod.startswith(root + "/") else mod
            top = rel.split("/")[0] if mod != root else ""
            group = top if top and tops[top] > 1 and "/" in rel else ""
            if group:
                groups[group] = {"id": group, "label": group}
            n = module_node(mod, rel.split("/", 1)[1] if group else _mod_label(mod, root), count)
            n["group"] = group
            nodes.append(n)
        edges = [{"from": a, "to": b, "label": f"{n} imports" if n > 1 else "1 import"} for (a, b), n in reduced.items()]
        mermaid, meta = render_mermaid({"groups": list(groups.values()), "nodes": nodes, "edges": edges})
        return {**base, "mermaid": mermaid, "nodes": meta, "mode": "modules",
                "summary": f"{len(modules)} modules from {len(files)} files · {len(reduced)} of {total_links} links"
                           + (f" ({dropped} implied links hidden)" if dropped else "")
                           + (f" · {folded} small folders grouped" if folded else "") + _cap_note(capped, len(reduced))}

    cent = depgraph.centrality({"edges": all_edges})
    keep = set(sorted(files, key=lambda p: -cent.get(p, 0))[:MAX_FILES])
    reduced, dropped = reduce(Counter((a, b) for a, b in all_edges if a in keep and b in keep))
    reduced, capped = _cap(reduced)
    dirs = Counter(posixpath.dirname(p) for p in keep)
    groups = {}
    nodes = []
    for p in sorted(keep):
        d = posixpath.dirname(p)
        g = d if len(dirs) > 1 else ""
        if g:
            groups[g] = {"id": g, "label": _mod_label(d, root) if d != root else (d or "(root)")}
        nodes.append(file_node(p, group=g))
    edges = [{"from": a, "to": b, "label": ""} for a, b in reduced]
    mermaid, meta = render_mermaid({"groups": list(groups.values()), "nodes": nodes, "edges": edges})
    return {**base, "mermaid": mermaid, "nodes": meta, "mode": "files",
            "summary": f"{len(keep)} of {len(files)} connected files · {len(reduced)} links"
                       + (f" ({dropped} implied links hidden)" if dropped else "") + _cap_note(capped, len(reduced))}
