"""Repository-level understanding: question routing and multi-source evidence.

Broad questions ("Who is it for?", "What does this project do?") carry almost no
searchable words, so keyword search alone retrieves whatever happens to share a
token (e.g. "target" -> `response_target`). For those questions we gather evidence
deliberately, in priority order, within the normal context budget:

  README / docs -> package manifest -> entry points -> registered routes and
  endpoints -> data models -> services

and give the model a REPOSITORY MAP built by static analysis (folders, endpoints,
models), so it knows what exists and never has to guess paths.
"""
import posixpath
import re
from dataclasses import dataclass

from app.services.index import Chunk, RepoIndex, tokenize

# ------------------------------------------------------------------ routing

# Matched on the raw question, before stopword removal, because the signal is in
# words like "who", "for", "what does it do".
_REPO_LEVEL_RX = re.compile(
    r"\bwho\s+(?:is|are)\s+(?:it|this|they|the\s+\w+)\s+(?:for|meant\s+for|built\s+for)\b"
    r"|\btarget(?:ed)?\s*(?:audience|audiance|users?|customers?|market|group)\b"
    r"|\b(?:audience|audiance|end[- ]users?|intended\s+(?:users?|for|audience))\b"
    r"|\bwho\s+(?:uses|would\s+use|should\s+use|can\s+use|is\s+the\s+user)\b"
    r"|\bwhere\s+(?:do|can|would|could|is|are|should)\s+(?:we|you|i|it|this|one|people)\s+(?:use|used|be\s+used|apply)\b"
    r"|\buse[- ]?cases?\b"
    r"|\bwhat\s+(?:does|is|do)\s+(?:it|(?:this|the)(?:\s+(?:project|app|application|repo|repository|platform|system|tool|service|codebase|library|package))?)"
    r"(?:\s+(?:do|does|for|about|used\s+for|meant\s+for))?\s*\??\s*$"
    r"|\bwhat\s+(?:is|are)\s+(?:the\s+)?(?:purpose|goal|aim|objective|main\s+idea)s?\b"
    r"|\b(?:purpose|overview|summar(?:y|ize|ise)|big\s+picture|high[- ]level|in\s+a\s+nutshell)\b"
    r"|\b(?:main|key|core)\s+(?:features?|functionalit(?:y|ies)|capabilit(?:y|ies)|modules?|components?)\b"
    r"|\bwhat\s+(?:features|functionality|capabilities)\b"
    r"|\bbusiness\s+(?:domain|logic|problem|case|value)\b"
    r"|\bwhat\s+problems?\b|\bproblems?\s+(?:does|do|it|this|they)\s+\w*\s*solv"
    r"|\bwhat\s+can\s+(?:it|this|i|we|you)\s+do\b"
    r"|\bhow\s+does\s+(?:it|this|the\s+(?:app|application|project|system|platform))\s+work\b"
    r"|\b(?:architecture|tech(?:nology)?\s*stack|built\s+with)\b",
    re.I,
)
_AUDIENCE_RX = re.compile(r"\bwho\b|audience|audiance|users?\b|customers?|use[- ]?cases?|where\s+.*\buse", re.I)


def is_repo_level(question: str) -> bool:
    return bool(_REPO_LEVEL_RX.search(question))


def asks_about_audience(question: str) -> bool:
    return bool(_AUDIENCE_RX.search(question))


# ------------------------------------------------------------------ static discovery

_DOC_RX = re.compile(r"(^|/)(readme|about|overview|introduction|intro|getting[-_]started|index)[^/]*\.(md|rst|txt|adoc)$", re.I)
_MANIFESTS = ("pyproject.toml", "package.json", "setup.cfg", "setup.py", "Cargo.toml", "pom.xml", "composer.json",
              "build.gradle", "build.gradle.kts", "go.mod", "Gemfile", "pubspec.yaml", "mix.exs", "requirements.txt")
_SKIP_RX = re.compile(r"(^|/)(tests?|spec|__tests__|examples?|docs?/api|migrations?|alembic/versions)/", re.I)

# endpoint declarations: (framework, regex with groups (method, path))
_ROUTE_PATTERNS = [
    re.compile(r"""@\w+(?:\.\w+)*\.(get|post|put|patch|delete|head|options|route|api_route|websocket)\(\s*(?:path\s*=\s*)?["']([^"']*)["']"""),  # FastAPI / Flask
    re.compile(r"""\b(?:app|router|server|api|routes)\.(get|post|put|patch|delete|all|use)\(\s*["'`]([^"'`]+)["'`]"""),  # Express / Koa / Hono
    re.compile(r"""\b(re_path|path|url)\(\s*r?["']([^"']*)["']\s*,"""),  # Django urls
    re.compile(r"""@(Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:value\s*=\s*|path\s*=\s*)?["']([^"']*)["']"""),  # Spring
    re.compile(r"""\b(?:r|router|e|g|mux)\.(GET|POST|PUT|PATCH|DELETE|HandleFunc|Handle)\(\s*["']([^"']+)["']"""),  # Go
    re.compile(r"""^\s*(get|post|put|patch|delete|resources?)\s+["':]([^"',\s]+)""", re.M),  # Rails routes.rb
]
_REGISTER_RX = re.compile(r"include_router\(|register_blueprint\(|\bapp\.use\(|urlpatterns\s*=|app\.mount\(|Route::|\.Group\(")

_MODEL_RX = re.compile(
    r"^\s*class\s+(\w+)\s*\(\s*(?:[\w.]*\b(?:Base|SQLModel|Model|Document|DeclarativeBase|TimeStampedModel|AbstractUser|Entity))\b"  # Python ORMs
    r"|^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:mongoose\.)?model\("  # Mongoose
    r"|^\s*model\s+(\w+)\s*\{"  # Prisma
    r"|^\s*class\s+(\w+)\s*<\s*(?:ApplicationRecord|ActiveRecord::Base)"  # Rails
    r"|@Entity[\s\S]{0,200}?\bclass\s+(\w+)",  # JPA / TypeORM
    re.M,
)
_MODEL_DIR_RX = re.compile(r"(^|/)(models?|entities|entity|domain|schemas?)(/|\.py$|\.ts$|\.js$)", re.I)
_SERVICE_DIR_RX = re.compile(r"(^|/)(services?|usecases?|use_cases|handlers|controllers|core)/", re.I)
_PEOPLE_RX = re.compile(r"user|role|tenant|owner|customer|client|member|admin|staff|technician|account|landlord|manager|"
                        r"employee|patient|student|teacher|doctor|driver|vendor|seller|buyer|agent|operator|guest|profile",
                        re.I)


@dataclass
class Route:
    path: str
    line: int
    method: str
    url: str


def find_routes(idx: RepoIndex) -> list[Route]:
    out = []
    for path, f in idx.files.items():
        if _SKIP_RX.search(path) or f["language"] in ("Markdown", "JSON", "YAML", "TOML", "Text"):
            continue
        for i, line in enumerate(f["content"].split("\n"), 1):
            if len(line) > 400:
                continue
            for rx in _ROUTE_PATTERNS:
                m = rx.search(line)
                if m:
                    method, url = m.group(1), m.group(2)
                    if method == "use" and not url.startswith("/"):
                        continue
                    out.append(Route(path, i, method.upper(), url or "/"))
                    break
    return out


def registration_files(idx: RepoIndex) -> list[tuple[str, int]]:
    hits = []
    for path, f in idx.files.items():
        if _SKIP_RX.search(path):
            continue
        for i, line in enumerate(f["content"].split("\n"), 1):
            if _REGISTER_RX.search(line):
                hits.append((path, i))
                break
    return hits


def find_models(idx: RepoIndex) -> list[tuple[str, str, int]]:
    """(class name, path, line) for data/domain models."""
    out = []
    for path, f in idx.files.items():
        if _SKIP_RX.search(path) or f["language"] in ("Markdown", "JSON", "YAML", "Text"):
            continue
        content = f["content"]
        for m in _MODEL_RX.finditer(content):
            name = next(g for g in m.groups() if g)
            if name in ("Base", "Model", "BaseModel"):
                continue
            out.append((name, path, content.count("\n", 0, m.start(m.lastindex or 0)) + 1))
    return out


def _lines(idx: RepoIndex, path: str) -> int:
    return idx.files[path]["content"].count("\n") + 1


def _window(idx: RepoIndex, path: str, start: int, size: int) -> Chunk:
    start = max(1, start)
    end = min(_lines(idx, path), start + size - 1)
    return Chunk(path, idx.files[path]["language"], start, end, idx.file_lines(path, start, end))


def _has_code(idx: RepoIndex, path: str) -> bool:
    return bool(idx.files[path]["content"].strip())


# ------------------------------------------------------------------ repository map (verified facts)

def repo_map(idx: RepoIndex, routes: list[Route] | None = None, models: list | None = None) -> str:
    routes = find_routes(idx) if routes is None else routes
    models = find_models(idx) if models is None else models
    lines = []
    dirs: dict[str, int] = {}
    for p in idx.files:
        parts = p.split("/")
        key = "/".join(parts[:2]) + "/" if len(parts) > 2 else (parts[0] + "/" if len(parts) > 1 else "(root files)")
        dirs[key] = dirs.get(key, 0) + 1
    lines.append("Folders (files): " + ", ".join(f"{d} ({n})" for d, n in sorted(dirs.items())[:30]))
    docs = sorted(p for p in idx.files if _DOC_RX.search(p))
    lines.append("Documentation files: " + (", ".join(docs[:8]) if docs else "none found (no README)"))
    if routes:
        shown = [f"{r.method} {r.url} ({r.path}:{r.line})" for r in routes[:25]]
        more = f" and {len(routes) - 25} more" if len(routes) > 25 else ""
        lines.append(f"HTTP endpoints found ({len(routes)}): " + "; ".join(shown) + more)
    else:
        lines.append("HTTP endpoints found: none")
    if models:
        shown = [f"{n} ({p})" for n, p, _ in models[:30]]
        lines.append(f"Data models found ({len(models)}): " + ", ".join(shown) + (" ..." if len(models) > 30 else ""))
    else:
        lines.append("Data models found: none")
    empty = sorted(p for p in idx.files if not _has_code(idx, p) and not p.endswith("__init__.py"))
    if empty:
        lines.append("Empty files: " + ", ".join(empty[:10]))
    return "REPOSITORY MAP (verified by static analysis; only paths listed here or in SOURCES exist):\n" + \
        "\n".join("- " + l for l in lines)


# ------------------------------------------------------------------ evidence selection

def repo_level_chunks(idx: RepoIndex, entry_points: list[str], question: str, budget: int,
                      max_sources: int = 12, per_file: int = 2) -> list[Chunk]:
    """Deterministic, diverse evidence for repository-level questions, within `budget` characters."""
    q_terms = set(tokenize(question))
    audience = asks_about_audience(question)
    picked: list[Chunk] = []
    used = 0
    per: dict[str, int] = {}

    def add(c: Chunk | None, reserve: int = 0) -> bool:
        nonlocal used
        if c is None or not c.text.strip() or len(picked) >= max_sources or per.get(c.path, 0) >= per_file:
            return False
        if any(o.path == c.path and not (c.end < o.start or c.start > o.end) for o in picked):
            return False
        cost = len(c.text) + 80
        if used + cost > budget - reserve and picked:
            return False
        picked.append(c)
        per[c.path] = per.get(c.path, 0) + 1
        used += cost
        return True

    # 1. README / docs: opening section, then sections whose heading matches the question
    docs = sorted((p for p in idx.files if _DOC_RX.search(p)), key=lambda p: (p.count("/"), "readme" not in p.lower(), p))
    for p in docs[:2]:
        n = _lines(idx, p)
        head = 0
        acc = 0
        for i, line in enumerate(idx.files[p]["content"].split("\n"), 1):
            acc += len(line) + 1
            head = i
            if acc > min(3500, budget // 3):
                break
        add(_window(idx, p, 1, head))
        for s in idx.files[p]["symbols"]:
            if s.get("kind") == "heading" and s["line"] > head and (q_terms & set(tokenize(s["name"])) or
                                                                   (audience and re.search(r"user|audience|who|use|feature|about", s["name"], re.I))):
                add(_window(idx, p, s["line"], min(40, n - s["line"] + 1)))
    # 2. package manifest at the root (name, description, dependencies)
    for name in _MANIFESTS:
        if name in idx.files and add(_window(idx, name, 1, 30)):
            break
    # 3. entry points
    for p in entry_points[:2]:
        if p in idx.files and _has_code(idx, p):
            add(_window(idx, p, 1, 45))
    # 4. route registration + the files that declare the most endpoints
    routes = find_routes(idx)
    for p, line in registration_files(idx)[:1]:
        add(_window(idx, p, line - 10, 40))
    by_file: dict[str, list[Route]] = {}
    for r in routes:
        by_file.setdefault(r.path, []).append(r)
    ranked = sorted(by_file.items(), key=lambda kv: (-len(q_terms & set(tokenize(kv[0]))), -len(kv[1]), kv[0]))
    for p, rs in ranked[:4]:
        first = rs[0].line
        add(_window(idx, p, first - 3, min(50, rs[-1].line - first + 15)), reserve=budget // 6)
    # 5. data models: one per file, people/roles first for audience questions, question terms next
    models = find_models(idx)
    seen_files = set()
    def model_rank(m):
        name, path, _ = m
        toks = set(tokenize(name + " " + path))
        people = 0
        if audience:  # a model named after people, or one that references them (e.g. owner_reference)
            people = 3 if _PEOPLE_RX.search(name) else (1 if _PEOPLE_RX.search(idx.file_lines(path, m[2], m[2] + 40)) else 0)
        return (-people - len(q_terms & toks), path)
    for name, path, line in sorted(models, key=model_rank):
        if path in seen_files:
            continue
        seen_files.add(path)
        add(_window(idx, path, line, 30), reserve=budget // 10)
    if not models:  # no ORM detected: fall back to files in model-like folders
        for p in sorted(p for p in idx.files if _MODEL_DIR_RX.search(p) and _has_code(idx, p))[:4]:
            add(_window(idx, p, 1, 30))
    # 6. services, if there is room
    for p in sorted(p for p in idx.files if _SERVICE_DIR_RX.search(p) and _has_code(idx, p) and not _SKIP_RX.search(p))[:3]:
        add(_window(idx, p, 1, 40))
    return picked
