"""Edge cases from the review checklist, all offline."""
import random
import socket
from types import SimpleNamespace

import httpx
import pytest

from app.services import depgraph, diagram, impact, ingest, llm
from tests.helpers import make_index


# ---------------------------------------------------------------- repository URLs

@pytest.fixture
def public_dns(monkeypatch):
    def fake(host, *a, **k):
        if host == "localhost":
            return [(socket.AF_INET, 0, 0, "", ("127.0.0.1", 0))]
        if host.endswith(".invalid"):
            raise socket.gaierror("nope")
        return [(socket.AF_INET, 0, 0, "", ("140.82.112.3", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", fake)


@pytest.mark.parametrize("url, expected", [
    ("https://github.com/pallets/flask", ("https://github.com/pallets/flask", "pallets/flask")),
    ("https://github.com/pallets/flask.git", ("https://github.com/pallets/flask", "pallets/flask")),
    ("pallets/flask", ("https://github.com/pallets/flask", "pallets/flask")),
    ("https://github.com/pallets/flask/issues", ("https://github.com/pallets/flask", "pallets/flask")),
    ("https://github.com/pallets/flask/pulls/123", ("https://github.com/pallets/flask", "pallets/flask")),
    ("https://github.com/Raghava-narne/Smart-prop/tree/rupa", ("https://github.com/Raghava-narne/Smart-prop#rupa", "Raghava-narne/Smart-prop")),
    ("https://github.com/o/r/tree/feature/x", ("https://github.com/o/r#feature/x", "o/r")),
    ("git@github.com:pallets/flask.git", ("https://github.com/pallets/flask", "pallets/flask")),
    ("https://gitlab.com/gitlab-org/cli/-/tree/main", ("https://gitlab.com/gitlab-org/cli#main", "gitlab-org/cli")),
])
def test_valid_urls(public_dns, url, expected):
    assert ingest.validate_repo_url(url) == expected


@pytest.mark.parametrize("url, msg", [
    ("https://github.com", "doesn't point to a repository"),
    ("https://github.com/onlyowner", "doesn't point to a repository"),
    ("http://localhost/a/b", "private network"),
    ("https://user:pw@github.com/o/r", "credentials"),
    ("ftp://github.com/o/r", "http(s)"),
    ("https://nohost.invalid/o/r", "Could not resolve"),
])
def test_rejected_urls(public_dns, url, msg):
    with pytest.raises(ingest.IngestError, match=msg.replace("(", r"\(").replace(")", r"\)")):
        ingest.validate_repo_url(url)


@pytest.mark.parametrize("stderr, msg", [
    ("fatal: Remote branch nope not found in upstream origin", "branch does not exist"),
    ("fatal: ambiguous argument 'HEAD': unknown revision or path not in the working tree.", "empty"),
    ("remote: Repository not found.\nfatal: repository 'https://github.com/x/y/' not found", "not found or not public"),
])
def test_git_error_messages(stderr, msg):
    assert msg in ingest._friendly_git_error(stderr)


# ---------------------------------------------------------------- dependency graph

def test_circular_imports_do_not_loop():
    files = [{"path": "pkg/a.py", "language": "Python", "imports": ["pkg.b"]},
             {"path": "pkg/b.py", "language": "Python", "imports": ["pkg.a"]}]
    g = depgraph.build_graph(files)
    assert {tuple(e) for e in g["edges"]} == {("pkg/a.py", "pkg/b.py"), ("pkg/b.py", "pkg/a.py")}
    assert depgraph.dependents(g, "pkg/a.py") == {"pkg/b.py": 1}


def _proj(nodes, edges):
    return SimpleNamespace(id="x", kind="git", source_url="https://github.com/o/r", commit_sha="abc", branch="main",
                           stats={"entry_points": []}, dep_graph={"nodes": nodes, "edges": edges, "external": {}})


def test_empty_graph(monkeypatch):
    monkeypatch.setattr(diagram, "get_index", lambda pid: make_index({"README.md": "# x\n"}))
    r = diagram.dependency_diagram(_proj([], []))
    assert r["mermaid"] is None or "-->" not in (r["mermaid"] or "")


def test_large_graph_is_capped(monkeypatch):
    paths = [f"src/pkg{i % 40}/sub{i % 7}/mod{i}.py" for i in range(1500)]
    random.seed(1)
    edges = sorted({(random.choice(paths), random.choice(paths)) for _ in range(6000)})
    files = {p: "x = 1\n" for p in paths}
    idx = SimpleNamespace(files={p: {"language": "Python", "content": c} for p, c in files.items()})
    monkeypatch.setattr(diagram, "get_index", lambda pid: idx)
    proj = _proj(paths, [list(e) for e in edges if e[0] != e[1]])
    overview = diagram.dependency_diagram(proj)
    assert overview["mermaid"].count("-->") <= diagram.MAX_EDGES
    every = diagram.dependency_diagram(proj, all_links=True)
    assert every["mermaid"].count("-->") <= diagram.MAX_EDGES


# ---------------------------------------------------------------- duplicate names

def test_duplicate_function_names_warn_and_path_qualifier_picks_one():
    idx = make_index({"a/x.py": "def get():\n    return 1\n", "b/y.py": "def get():\n    return 2\n"})
    both = impact.resolve_targets(idx, "", ["get"])
    assert impact.ambiguity_warnings(both)
    one = impact.resolve_targets(idx, "", ["b/y.py::get"])
    assert [t["path"] for t in one] == ["b/y.py"] and not impact.ambiguity_warnings(one)


# ---------------------------------------------------------------- Groq failures

@pytest.fixture
def groq(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "groq")
    monkeypatch.setattr(s, "groq_api_key", "gsk_fake")

    def use(handler):
        monkeypatch.setattr(llm, "_groq_client",
                            lambda: httpx.Client(base_url=s.groq_url, transport=httpx.MockTransport(handler), timeout=5))
    return use


def _collect():
    got = []
    with pytest.raises(llm.LLMError) as e:
        for t in llm.stream_chat([{"role": "user", "content": "hi"}]):
            got.append(t)
    return got, str(e.value)


def test_groq_rate_limit(groq):
    groq(lambda req: httpx.Response(429, headers={"retry-after": "17"}, json={"error": {"message": "rate limited"}}))
    _, msg = _collect()
    assert "All Groq models failed" in msg


def test_groq_invalid_key(groq):
    groq(lambda req: httpx.Response(401, json={"error": {"message": "Invalid API Key"}}))
    _, msg = _collect()
    assert "key" in msg.lower()


def test_groq_offline(groq):
    def h(req):
        raise httpx.ConnectError("no route", request=req)
    groq(h)
    _, msg = _collect()
    assert "Groq" in msg


def test_groq_cut_off_mid_answer(groq):
    def h(req):
        def gen():
            yield b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
            raise httpx.ReadError("connection reset")
        return httpx.Response(200, content=gen(), headers={"content-type": "text/event-stream"})
    groq(h)
    got, msg = _collect()
    assert got == ["Hello "] and "cut off" in msg


# ---------------------------------------------------------------- database errors

@pytest.mark.parametrize("err, msg", [
    ('connection failed: FATAL:  password authentication failed for user "postgres"', "rejected the password"),
    ('FATAL:  database "nope" does not exist', "'nope' does not exist"),
    ('FATAL:  role "bob" does not exist', "does not exist"),
    ("connection failed: Connection refused", "Can't reach PostgreSQL"),
])
def test_database_error_messages(err, msg):
    from app import db
    assert msg in db.describe_db_error(Exception(err))


# ---------------------------------------------------------------- DATABASE_URL copy-paste slips

@pytest.mark.parametrize("raw, expected", [
    ("postgresql://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
    ("postgres://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
    ('  "postgresql+psycopg://u:p@h:5432/db"\n', "postgresql+psycopg://u:p@h:5432/db"),
    ("DATABASE_URL=postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
    ("sqlite:///x.db", "sqlite:///x.db"),
])
def test_database_url_is_normalized(raw, expected):
    from app.db import normalize_url, url_problem
    assert normalize_url(raw) == expected and url_problem(expected) is None


@pytest.mark.parametrize("url, hint", [
    ("postgresql+psycopg://postgres.x:[YOUR-DATABASE-PASSWORD]@h:5432/postgres", "placeholder"),
    ("postgresql+psycopg://postgres.x:p@ss@h:5432/postgres", "%40"),
    ("postgresql+psycopg://u:p w@h/db", "space"),
    ("aws-1-eu-west-1.pooler.supabase.com:5432/postgres", "must start with"),
])
def test_bad_database_url_explained_without_echoing_it(url, hint):
    from app.db import url_problem
    msg = url_problem(url)
    assert hint in msg and "ss@h" not in msg and "p w" not in msg


def test_slash_in_password_is_explained():
    from app.db import url_problem
    assert "%2F" in url_problem("postgresql+psycopg://u:sec/ret@h:5432/db")
