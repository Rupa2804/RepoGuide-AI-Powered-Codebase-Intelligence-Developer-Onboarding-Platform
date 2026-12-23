"""Background jobs: ingest a project, then generate overview / onboarding."""
import logging
import posixpath

from sqlalchemy import delete

from app import prompts
from app.config import get_settings
from app.db import session_scope
from app.models import File, Project
from app.services import depgraph, ingest, llm, techstack
from app.services.agent import (format_sources, generate_grounded, project_facts, readme_chunks, retrieve,
                                to_sources)
from app.services.index import Chunk, drop_index, get_index
from app.services.languages import extract

log = logging.getLogger(__name__)


def _set_status(project_id: str, status: str, detail: str = "") -> None:
    with session_scope() as db:
        p = db.get(Project, project_id)
        if p:
            p.status, p.status_detail = status, detail


def _store_files(project_id: str, files: list[dict]) -> None:
    with session_scope() as db:
        db.execute(delete(File).where(File.project_id == project_id))
        for f in files:
            syms, imps = extract(f["content"], f["language"])
            f["symbols"], f["imports"] = syms, imps
            db.add(File(project_id=project_id, path=f["path"], language=f["language"],
                        lines=f["content"].count("\n") + 1, content=f["content"].replace("\x00", ""),
                        symbols=syms, imports=imps))


def _analyze(project_id: str, files: list[dict], extra_stats: dict) -> None:
    stack, langs = techstack.detect(files)
    graph = depgraph.build_graph(files)
    entries = techstack.entry_points(files)
    with session_scope() as db:
        p = db.get(Project, project_id)
        p.tech_stack = stack
        p.dep_graph = graph
        p.stats = {
            **extra_stats,
            "files": len(files),
            "lines": sum(f["content"].count("\n") + 1 for f in files),
            "symbols": sum(len(f.get("symbols", [])) for f in files),
            "languages": langs,
            "entry_points": entries,
            "dep_edges": len(graph["edges"]),
        }


def run_git_ingest(project_id: str, url: str) -> None:
    path = None
    try:
        _set_status(project_id, "cloning", "Cloning repository (shallow)...")
        path, branch, sha = ingest.clone(url)
        with session_scope() as db:
            p = db.get(Project, project_id)
            p.branch, p.commit_sha = branch, sha
        _set_status(project_id, "indexing", "Reading files and extracting symbols...")
        files, wstats = ingest.walk_repo(path)
        if not files:
            raise ingest.IngestError("No readable source files were found in this repository.")
        _store_files(project_id, files)
        _set_status(project_id, "indexing", "Building dependency graph and detecting tech stack...")
        _analyze(project_id, files, wstats)
        drop_index(project_id)
        _generate_overview(project_id)
    except ingest.IngestError as e:
        _set_status(project_id, "error", str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("ingest failed")
        _set_status(project_id, "error", f"Unexpected error: {e}")
    finally:
        if path:
            ingest.remove_dir(path)


def run_readme_ingest(project_id: str, filename: str, text: str) -> None:
    try:
        _set_status(project_id, "indexing", "Reading README...")
        files = [{"path": filename, "language": "Markdown", "content": text.replace("\r\n", "\n")}]
        _store_files(project_id, files)
        stack = _stack_from_text(filename, text)
        with session_scope() as db:
            p = db.get(Project, project_id)
            p.tech_stack = stack
            p.stats = {"files": 1, "lines": text.count("\n") + 1, "sections": len(files[0]["symbols"])}
        drop_index(project_id)
        _generate_overview(project_id)
    except Exception as e:  # noqa: BLE001
        log.exception("readme ingest failed")
        _set_status(project_id, "error", f"Unexpected error: {e}")


def _stack_from_text(path: str, text: str) -> list[dict]:
    """Technologies *mentioned* in a README, each with the line it appears on."""
    import re

    found = {}
    lines = text.split("\n")
    names = {disp: cat for disp, cat in techstack.KNOWN.values()}
    names.update({"Python": "Language", "JavaScript": "Language", "TypeScript": "Language", "Java": "Language",
                  "Golang": "Language", "Rust": "Language", "Docker": "Infrastructure", "PostgreSQL": "ORM / database",
                  "MySQL": "ORM / database", "MongoDB": "ORM / database", "SQLite": "ORM / database",
                  "Kubernetes": "Infrastructure", "Node.js": "Runtime", "C++": "Language", "C#": "Language"})
    for name, cat in names.items():
        rx = re.compile(r"(?<![\w.])" + re.escape(name) + r"(?![\w])", re.I if len(name) > 3 else 0)
        for i, line in enumerate(lines, 1):
            if rx.search(line):
                found[name] = {"name": name, "category": cat, "evidence": {"path": path, "line": i}, "mentioned": True}
                break
    return list(found.values())


def _generate_overview(project_id: str) -> None:
    """Mark the project ready (chat works immediately), then write the overview."""
    with session_scope() as db:
        p = db.get(Project, project_id)
        p.status, p.status_detail = "ready", ""
        p.overview = {"pending": True}
        db.flush()
        db.expunge(p)
    idx = get_index(project_id)
    budget = get_settings().context_chars
    chunks: list[Chunk] = list(readme_chunks(idx, min(4000, budget // 2)))
    if p.kind == "git":
        for path in (p.stats or {}).get("entry_points", [])[:3]:
            n = min(40, idx.files[path]["content"].count("\n") + 1)
            chunks.append(Chunk(path, idx.files[path]["language"], 1, n, idx.file_lines(path, 1, n)))
        for path in idx.files:
            if path.count("/") == 0 and posixpath.basename(path) in techstack.MANIFESTS:
                n = min(30, idx.files[path]["content"].count("\n") + 1)
                chunks.append(Chunk(path, idx.files[path]["language"], 1, n, idx.file_lines(path, 1, n)))
        have = {(c.path, c.start) for c in chunks}
        for c in retrieve(idx, "main purpose architecture flow install setup run usage configuration", k=6):
            if (c.path, c.start) not in have:
                chunks.append(c)
    else:
        chunks = retrieve(idx, "overview install setup usage requirements architecture", k=12) or chunks
    kept, used = [], 0
    for c in chunks:
        if used + len(c.text) > budget and kept:
            continue
        kept.append(c)
        used += len(c.text)
    sources = to_sources(p, kept[:12])
    system = prompts.OVERVIEW_SYSTEM.format(rules=prompts.GROUNDING_RULES)
    context = project_facts(p, idx) + "\n\n" + format_sources(sources)
    try:
        result = {}
        for ev in generate_grounded(system, context, "Write the project overview.", sources, idx):
            if ev["type"] == "done":
                result = ev
        overview = {"content": result["content"], "citations": result["citations"], "warnings": result["warnings"]}
    except llm.LLMError as e:
        overview = {"content": "", "citations": [], "warnings": [], "error": f"The overview could not be generated: {e}"}
    with session_scope() as db:
        p = db.get(Project, project_id)
        if p:  # may have been deleted meanwhile
            p.overview = overview


# ------------------------------------------------------------ onboarding

def reading_path(project: Project) -> list[dict]:
    idx = get_index(project.id)
    path: list[str] = []
    readme = readme_chunks(idx)
    if readme:
        path.append(readme[0].path)
    for p in idx.files:
        if p.count("/") == 0 and posixpath.basename(p) in techstack.MANIFESTS:
            path.append(p)
            break
    path.extend((project.stats or {}).get("entry_points", [])[:3])
    cent = sorted(depgraph.centrality(project.dep_graph or {}).items(), key=lambda kv: -kv[1])
    for p, _ in cent:
        if len(path) >= 9:
            break
        if "test" not in p.lower():
            path.append(p)
    seen, out = set(), []
    for p in path:
        if p not in seen and p in idx.files:
            seen.add(p)
            syms = [s["name"] for s in idx.files[p]["symbols"] if s.get("kind") != "heading"][:6]
            out.append({"path": p, "symbols": syms, "language": idx.files[p]["language"],
                        "lines": idx.files[p]["content"].count("\n") + 1})
    return out


def onboarding_stream(project: Project, level: str):
    idx = get_index(project.id)
    path = reading_path(project)
    yield {"type": "reading_path", "items": path}
    chunks: list[Chunk] = []
    budget = 0
    for item in path:
        n = min(45, item["lines"])
        c = Chunk(item["path"], item["language"], 1, n, idx.file_lines(item["path"], 1, n))
        if budget + len(c.text) > 18000:
            break
        budget += len(c.text)
        chunks.append(c)
    sources = to_sources(project, chunks)
    yield {"type": "sources", "sources": [s.as_dict() for s in sources]}
    system = prompts.ONBOARDING_SYSTEM.format(rules=prompts.GROUNDING_RULES, level=prompts.LEVELS.get(level, prompts.LEVELS["balanced"]))
    context = (project_facts(project, idx) + "\n\nREADING PATH: " + ", ".join(i["path"] for i in path)
               + "\n\n" + format_sources(sources))
    yield from generate_grounded(system, context, "Write the onboarding guide.", sources, idx)
