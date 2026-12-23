"""Build an internal file-level dependency graph by resolving import statements
to files that actually exist in the repository. Nothing here is guessed by an LLM:
every edge comes from a concrete import line, so every edge is verifiable.
"""
import posixpath
import sys
from collections import defaultdict, deque
from pathlib import PurePosixPath

from app.services.languages import CODE_LANGS

JS_EXTS = ["", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
           "/index.ts", "/index.tsx", "/index.js", "/index.jsx"]


def _module_index(paths: list[str]) -> dict[str, str]:
    """Dotted module name -> path, for every suffix of the path (python, java, etc.)."""
    idx: dict[str, str] = {}
    for p in paths:
        pp = PurePosixPath(p)
        parts = list(pp.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        for i in range(len(parts)):
            key = ".".join(parts[i:])
            if key:
                idx.setdefault(key, p)
    return idx


def resolve_import(src: str, imp: str, language: str, paths: set[str], modidx: dict[str, str],
                   basename_idx: dict[str, list[str]]) -> str | None:
    src_dir = posixpath.dirname(src)
    if language == "Python":
        if imp.startswith("."):
            level = len(imp) - len(imp.lstrip("."))
            base = src_dir
            for _ in range(level - 1):
                base = posixpath.dirname(base)
            rest = imp.lstrip(".").replace(".", "/")
            cand = posixpath.normpath(posixpath.join(base, rest)) if rest else base
            for c in (cand + ".py", cand + "/__init__.py"):
                if c in paths:
                    return c
            return None
        return modidx.get(imp) or (modidx.get(imp.rsplit(".", 1)[0]) if "." in imp else None)
    if language in {"JavaScript", "TypeScript", "Vue", "Svelte", "Astro"}:
        if imp.startswith((".", "/")) or imp.startswith(("@/", "~/", "src/")):
            if imp.startswith(("@/", "~/")):
                # path alias: usually the nearest enclosing src/ folder (frontend/src/...), else a top-level src/
                parts = src_dir.split("/")
                roots = ["/".join(parts[:i + 1]) for i in range(len(parts) - 1, -1, -1) if parts[i] == "src"] + ["src", ""]
                bases = [posixpath.join(r, imp[2:]) if r else imp[2:] for r in roots]
            elif imp.startswith("/"):
                bases = [imp.lstrip("/")]
            else:
                bases = [posixpath.normpath(posixpath.join(src_dir, imp))]
            for base in bases:
                for ext in JS_EXTS:
                    if base + ext in paths:
                        return base + ext
        return None
    if language in {"C", "C++", "Objective-C"}:
        cand = posixpath.normpath(posixpath.join(src_dir, imp))
        if cand in paths:
            return cand
        hits = [p for p in basename_idx.get(posixpath.basename(imp), []) if p.endswith(imp)]
        return hits[0] if len(hits) == 1 else None
    if language in {"Ruby", "Shell", "Dart", "Lua", "PHP"}:
        cand = posixpath.normpath(posixpath.join(src_dir, imp))
        for ext in ("", ".rb", ".sh", ".dart", ".lua", ".php"):
            if cand + ext in paths:
                return cand + ext
        if language == "Lua":
            return modidx.get(imp)
        if language == "PHP":
            return modidx.get(imp.replace("\\", "."))
        return None
    if language == "Rust":
        if imp.startswith(("crate::", "super::", "self::")):
            name = imp.split("::")[1]
        elif "::" not in imp:  # `mod foo;`
            name = imp
        else:  # external crate
            name = None
        if name:
            for c in (posixpath.join(src_dir, name + ".rs"), posixpath.join(src_dir, name, "mod.rs"),
                      posixpath.join("src", name + ".rs"), posixpath.join("src", name, "mod.rs")):
                if c in paths:
                    return c
        return None
    if language == "Go":
        # Import paths end with the package directory; map to any file in that dir.
        tail = imp.split("/")
        for n in range(min(3, len(tail)), 0, -1):
            d = "/".join(tail[-n:])
            hits = [p for p in paths if posixpath.dirname(p).endswith(d) and p.endswith(".go")]
            if hits:
                return sorted(hits)[0]
        return None
    # Java / Kotlin / Scala / C# / Elixir: dotted names
    hit = modidx.get(imp)
    if hit:
        return hit
    if "." in imp:  # import of a class inside a module
        return modidx.get(imp.rsplit(".", 1)[0])
    return None


def build_graph(files: list[dict]) -> dict:
    """files: [{path, language, imports}] -> {nodes, edges, external}"""
    code = [f for f in files if f["language"] in CODE_LANGS]
    paths = {f["path"] for f in files}
    # one module index per language so `import app` never resolves to app.js
    by_lang: dict[str, list[str]] = defaultdict(list)
    for f in code:
        by_lang[f["language"]].append(f["path"])
    modidx_by_lang = {lang: _module_index(ps) for lang, ps in by_lang.items()}
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    basename_idx: dict[str, list[str]] = defaultdict(list)
    for p in paths:
        basename_idx[posixpath.basename(p)].append(p)

    edges, external = set(), defaultdict(int)
    for f in code:
        for imp in f.get("imports", []):
            modidx = modidx_by_lang.get(f["language"], {})
            tgt = resolve_import(f["path"], imp, f["language"], paths, modidx, basename_idx)
            if tgt and tgt != f["path"]:
                edges.add((f["path"], tgt))
            elif not tgt and not imp.startswith((".", "/")):
                root = imp.replace("::", ".").replace("\\", ".").split("/")[0].split(".")[0]
                if imp.startswith("@") and "/" in imp:
                    root = "/".join(imp.split("/")[:2])
                internal = root in modidx or imp.startswith(("@/", "~/"))
                if root and not internal and not (f["language"] == "Python" and root in stdlib):
                    external[root] += 1
    nodes = sorted({p for e in edges for p in e} | {f["path"] for f in code})
    return {
        "nodes": nodes,
        "edges": sorted([list(e) for e in edges]),
        "external": dict(sorted(external.items(), key=lambda kv: -kv[1])[:40]),
    }


def dependents(graph: dict, target: str, max_depth: int = 4) -> dict[str, int]:
    """Files that (transitively) import `target`, mapped to their distance."""
    rev = defaultdict(set)
    for a, b in graph.get("edges", []):
        rev[b].add(a)
    seen = {target: 0}
    q = deque([target])
    while q:
        cur = q.popleft()
        if seen[cur] >= max_depth:
            continue
        for d in rev[cur]:
            if d not in seen:
                seen[d] = seen[cur] + 1
                q.append(d)
    seen.pop(target)
    return seen


def dependencies(graph: dict, target: str) -> list[str]:
    return sorted(b for a, b in graph.get("edges", []) if a == target)


def centrality(graph: dict) -> dict[str, int]:
    deg: dict[str, int] = defaultdict(int)
    for a, b in graph.get("edges", []):
        deg[b] += 2  # being imported matters more than importing
        deg[a] += 1
    return deg


def load_bearing(graph: dict, n: int = 10) -> list[dict]:
    """Files that the most other files depend on: direct importers and everything reaching them transitively."""
    direct: dict[str, set] = defaultdict(set)
    for a, b in graph.get("edges", []):
        if a != b:
            direct[b].add(a)
    shortlist = sorted(direct, key=lambda f: -len(direct[f]))[: n * 3]
    rows = [{"path": f, "direct": len(direct[f]), "total": len(dependents(graph, f, max_depth=8))} for f in shortlist]
    rows.sort(key=lambda r: (-r["total"], -r["direct"], r["path"]))
    return rows[:n]
