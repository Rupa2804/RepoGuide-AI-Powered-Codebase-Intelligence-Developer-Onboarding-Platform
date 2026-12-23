"""Change impact analysis.

Static part (verified): reverse import graph + word-boundary symbol references.
AI part: explanation of risk and a safe-change checklist, grounded in the
reference lines found by the static part.
"""
import re
from collections.abc import Iterator

from app import prompts
from app.models import Project
from app.services import depgraph
from app.services.agent import (Source, format_sources, generate_grounded, mentioned_files,
                                mentioned_symbols, project_facts, source_url)
from app.services.index import Chunk, RepoIndex, get_index

TEST_RX = re.compile(r"(^|/)(tests?|__tests__|spec)(/|$)|(_test|\.test|\.spec|_spec)\.|(^|/)test_", re.I)


def resolve_targets(idx: RepoIndex, text: str, explicit: list[str] | None = None) -> list[dict]:
    targets = []
    for t in explicit or []:
        t = t.strip()
        if t in idx.files:
            targets.append({"kind": "file", "path": t})
        elif t in idx.symbols:
            for path, line in idx.symbols[t][:3]:
                targets.append({"kind": "symbol", "name": t, "path": path, "line": line})
    if not targets and text:
        for p in mentioned_files(idx, text):
            targets.append({"kind": "file", "path": p})
        for s in mentioned_symbols(idx, text):
            for path, line in idx.symbols[s][:3]:
                targets.append({"kind": "symbol", "name": s, "path": path, "line": line})
    return targets[:6]


def _references(idx: RepoIndex, name: str, exclude: tuple[str, int] | None = None, limit: int = 40) -> list[tuple[str, int, str]]:
    rx = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
    out = []
    for path, f in idx.files.items():
        if name not in f["content"]:
            continue
        for i, line in enumerate(f["content"].split("\n"), 1):
            if rx.search(line) and (path, i) != exclude:
                out.append((path, i, line.strip()[:200]))
                if len(out) >= limit:
                    return out
    return out


def analyze_targets(project: Project, idx: RepoIndex, targets: list[dict]) -> dict:
    graph = project.dep_graph or {}
    target_files = sorted({t["path"] for t in targets})
    direct: dict[str, set] = {}
    transitive: dict[str, int] = {}
    refs: list[tuple[str, int, str]] = []

    for tf in target_files:
        for dep, dist in depgraph.dependents(graph, tf).items():
            if dist == 1:
                direct.setdefault(dep, set()).add(tf)
            elif dep not in target_files:
                transitive[dep] = min(transitive.get(dep, 99), dist)

    names = [t["name"] for t in targets if t["kind"] == "symbol"]
    if not names:  # whole-file change: look for uses of its top-level symbols in dependents
        for tf in target_files:
            syms = [s["name"] for s in idx.files[tf]["symbols"] if s.get("kind") in ("function", "class", "type", "method")]
            names.extend(syms[:15])
    for t in targets:
        if t["kind"] == "symbol":
            for r in _references(idx, t["name"], exclude=(t["path"], t["line"])):
                refs.append(r)
                if r[0] not in target_files:
                    direct.setdefault(r[0], set()).add(t["path"])
    if not any(t["kind"] == "symbol" for t in targets):
        dep_set = set(direct)
        for n in dict.fromkeys(names):
            if len(n) < 4:
                continue
            for r in _references(idx, n, limit=60):
                if r[0] in dep_set:
                    refs.append(r)

    for d in direct:
        transitive.pop(d, None)
    tests = sorted({p for p in list(direct) + list(transitive) if TEST_RX.search(p)})
    entry = set((project.stats or {}).get("entry_points", []))
    touches_entry = sorted(entry & (set(direct) | set(transitive) | set(target_files)))

    n_direct, n_trans = len(direct), len(transitive)
    if n_direct >= 8 or touches_entry and n_direct >= 3:
        risk = "High"
    elif n_direct >= 3 or n_trans >= 5:
        risk = "Medium"
    else:
        risk = "Low"

    lines = [f"Targets: " + ", ".join(t["path"] + (f" :: {t['name']} (line {t['line']})" if t["kind"] == "symbol" else "") for t in targets),
             f"Heuristic risk (from dependent counts): {risk}",
             f"Direct dependents ({n_direct}): " + (", ".join(sorted(direct)[:25]) or "none found"),
             f"Transitive dependents ({n_trans}): " + (", ".join(sorted(transitive, key=transitive.get)[:25]) or "none found"),
             f"Related tests: " + (", ".join(tests) or "none found"),
             f"Entry points affected: " + (", ".join(touches_entry) or "none")]
    if refs:
        lines.append("Reference lines:")
        lines.extend(f"  {p}:{ln}  {txt}" for p, ln, txt in refs[:30])

    public = {
        "targets": targets, "risk": risk,
        "direct": [{"path": p, "via": sorted(v), "url": source_url(project, p)} for p, v in sorted(direct.items())],
        "transitive": [{"path": p, "depth": d, "url": source_url(project, p)} for p, d in sorted(transitive.items(), key=lambda kv: kv[1])],
        "tests": tests, "entry_points": touches_entry,
        "references": [{"path": p, "line": ln, "text": txt, "url": source_url(project, p, ln)} for p, ln, txt in refs[:60]],
    }
    return {"summary_text": "\n".join(lines), "public": public, "refs": refs}


def impact_stream(project: Project, targets_in: list[str], description: str, level: str) -> Iterator[dict]:
    idx = get_index(project.id)
    targets = resolve_targets(idx, description, targets_in)
    if not targets:
        yield {"type": "error", "message": "Could not find those files or symbols in the repository. Pick a file from the list or type an exact function/class name."}
        return
    report = analyze_targets(project, idx, targets)
    yield {"type": "impact", "report": report["public"]}

    # Evidence: the target code + windows around reference lines
    chunks: list[Chunk] = []
    for t in targets[:3]:
        f = idx.files[t["path"]]
        start = t.get("line", 1)
        end = min(start + 60, f["content"].count("\n") + 1)
        chunks.append(Chunk(t["path"], f["language"], start, end, idx.file_lines(t["path"], start, end)))
    seen = set()
    for p, ln, _ in report["refs"]:
        if p in seen or len(chunks) >= 12:
            continue
        seen.add(p)
        s, e = max(1, ln - 6), ln + 8
        chunks.append(Chunk(p, idx.files[p]["language"], s, e, idx.file_lines(p, s, e)))
    sources = [Source(i, c.path, c.start, c.end, c.language, c.text, source_url(project, c.path, c.start, c.end))
               for i, c in enumerate(chunks, 1)]
    yield {"type": "sources", "sources": [s.as_dict() for s in sources]}

    system = prompts.IMPACT_SYSTEM.format(rules=prompts.GROUNDING_RULES, level=prompts.LEVELS.get(level, prompts.LEVELS["balanced"]))
    context = (project_facts(project, idx) + "\n\nDEPENDENCY ANALYSIS (static, verified):\n" + report["summary_text"]
               + "\n\n" + format_sources(sources))
    q = f"Analyze the impact of this change: {description or 'modifying ' + ', '.join(targets_in)}"
    yield from generate_grounded(system, context, q, sources, idx)
