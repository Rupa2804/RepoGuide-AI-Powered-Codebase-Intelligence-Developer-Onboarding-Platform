"""Build in-memory repositories and projects without git, a database or the network."""
from types import SimpleNamespace

from app.services import agent
from app.services.index import index_from_rows
from app.services.languages import detect_language, extract
from app.services.techstack import entry_points


def make_index(files: dict[str, str]):
    rows = []
    for path, content in files.items():
        lang = detect_language(path) or "Text"
        syms, imps = extract(content, lang)
        rows.append((path, lang, content, syms, imps))
    return index_from_rows(rows)


def make_project(files: dict[str, str], name="demo", kind="git"):
    idx = make_index(files)
    eps = entry_points([{"path": p, "language": f["language"], "content": f["content"]} for p, f in idx.files.items()])
    project = SimpleNamespace(id=f"test-{name}", name=name, kind=kind, source_url="https://github.com/o/" + name,
                              commit_sha="abc123", branch="main", tech_stack=[], stats={"entry_points": eps, "languages": {}})
    return project, idx


def run_answer(monkeypatch, project, idx, question, history=None):
    """Run agent.answer and return (sources, done-event)."""
    monkeypatch.setattr(agent, "get_index", lambda pid: idx)
    sources, done = None, None
    for ev in agent.answer(project, question, history or []):
        if ev["type"] == "sources":
            sources = ev["sources"]
        elif ev["type"] == "done":
            done = ev
    return sources, done
