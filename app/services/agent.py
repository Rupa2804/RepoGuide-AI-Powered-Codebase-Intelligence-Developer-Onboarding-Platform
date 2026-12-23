"""The RepoGuide agent: retrieve evidence -> generate grounded answer -> verify.

Pipeline for every answer
1. Route: find files / symbols the question names explicitly, and detect
   change-impact questions (handled by static analysis first).
2. Retrieve: BM25 over code-aware chunks, merged with the explicit hits.
3. Generate: the local LLM answers using numbered sources only.
4. Verify: citations that point to non-existent sources are removed, and
   backticked paths/identifiers that do not exist in the repo are flagged.
"""
import fnmatch
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass

from app import prompts
from app.config import get_settings
from app.models import Project
from app.services import llm, repomap
from app.services.index import Chunk, RepoIndex, get_index, tokenize
from app.services.languages import EXT_LANG

_FILE_EXTS = set(EXT_LANG) | {".md", ".txt", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".lock", ".env", ".xml", ".csv"}

IMPACT_RX = re.compile(
    r"\b(impact|affect|break|breaks|depends? on|dependents?|who uses|what uses|ripple)\b|"
    r"\bif (?:i|we) (?:change|modify|edit|remove|delete|rename|refactor|update)\b",
    re.I,
)


@dataclass
class Source:
    n: int
    path: str
    start: int
    end: int
    language: str
    text: str
    url: str | None = None

    def as_dict(self) -> dict:
        return {"n": self.n, "path": self.path, "start": self.start, "end": self.end,
                "language": self.language, "text": self.text, "url": self.url}


def source_url(project: Project, path: str, start: int | None = None, end: int | None = None) -> str | None:
    if project.kind != "git" or not project.source_url:
        return None
    base = project.source_url.split("#")[0]
    ref = project.commit_sha or project.branch or "HEAD"
    url = f"{base}/blob/{ref}/{path}"
    if start:
        url += f"#L{start}" + (f"-L{end}" if end and end != start else "")
    return url


# ------------------------------------------------------------- retrieval

def mentioned_files(idx: RepoIndex, text: str) -> list[str]:
    hits = []
    low = text.lower()
    for p in idx.files:
        base = posixpath.basename(p).lower()
        if p.lower() in low or (len(base) > 4 and "." in base and re.search(r"(?<![\w/.-])" + re.escape(base) + r"(?![\w-])", low)):
            hits.append(p)
    hits.sort(key=lambda p: -len(p))
    return hits[:4]


def mentioned_symbols(idx: RepoIndex, text: str) -> list[str]:
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text))
    hits = [w for w in words if w in idx.symbols and len(idx.symbols[w]) <= 5]
    hits.sort(key=lambda w: (-len(w)))
    return hits[:4]


def _symbol_chunk(idx: RepoIndex, path: str, line: int) -> Chunk:
    f = idx.files[path]
    end = line + 40
    for s in f["symbols"]:
        if s.get("line") == line and s.get("end"):
            end = min(s["end"], line + 80)
    total = f["content"].count("\n") + 1
    end = min(end, total)
    return Chunk(path, f["language"], line, end, idx.file_lines(path, line, end))


def retrieve(idx: RepoIndex, query: str, extra_query: str = "", k: int = 10) -> list[Chunk]:
    budget = get_settings().context_chars
    picked: list[Chunk] = []

    for path in mentioned_files(idx, query):
        f = idx.files[path]
        n = f["content"].count("\n") + 1
        picked.append(Chunk(path, f["language"], 1, min(n, 120), idx.file_lines(path, 1, min(n, 120))))
    for name in mentioned_symbols(idx, query):
        for path, line in idx.symbols[name][:2]:
            picked.append(_symbol_chunk(idx, path, line))

    for c, _ in idx.bm25.search(query + " " + extra_query, k=k):
        picked.append(c)

    # de-duplicate overlapping ranges, keep order, respect budget
    out: list[Chunk] = []
    used = 0
    for c in picked:
        if any(o.path == c.path and not (c.end < o.start or c.start > o.end) for o in out):
            continue
        cost = len(c.text) + 80
        if used + cost > budget:
            if not out:  # always keep at least one, truncated
                c = Chunk(c.path, c.language, c.start, c.start + 60, "\n".join(c.text.split("\n")[:60]))
                out.append(c)
            continue
        out.append(c)
        used += cost
    return out


def readme_chunks(idx: RepoIndex, max_chars: int = 3500) -> list[Chunk]:
    for p in sorted(idx.files, key=lambda p: (p.count("/"), p)):
        if posixpath.basename(p).lower().startswith("readme"):
            f = idx.files[p]
            lines = f["content"].split("\n")
            acc, end = 0, 0
            for i, line in enumerate(lines, 1):
                acc += len(line) + 1
                end = i
                if acc > max_chars:
                    break
            return [Chunk(p, f["language"], 1, end, "\n".join(lines[:end]))]
    return []


def to_sources(project: Project, chunks: list[Chunk]) -> list[Source]:
    return [Source(i, c.path, c.start, c.end, c.language, c.text, source_url(project, c.path, c.start, c.end))
            for i, c in enumerate(chunks, 1)]


def format_sources(sources: list[Source]) -> str:
    parts = []
    for s in sources:
        numbered = "\n".join(f"{s.start + i:>5} | {line}" for i, line in enumerate(s.text.split("\n")))
        parts.append(f"[{s.n}] {s.path} (lines {s.start}-{s.end})\n{numbered}")
    return "SOURCES:\n\n" + "\n\n".join(parts)


def project_facts(project: Project, idx: RepoIndex) -> str:
    lines = [f"Name: {project.name}", f"Source: {'README file' if project.kind == 'readme' else project.source_url}"]
    if project.tech_stack:
        lines.append("Detected tech stack: " + ", ".join(f"{t['name']} ({t['category']})" for t in project.tech_stack))
    st = project.stats or {}
    if st.get("languages"):
        lines.append("Languages by lines of code: " + ", ".join(f"{k} {v}%" for k, v in st["languages"].items()))
    if st.get("entry_points"):
        lines.append("Likely entry points: " + ", ".join(st["entry_points"]))
    if project.kind == "readme":
        lines.append(prompts.README_NOTE)
    return "PROJECT FACTS (verified by static analysis):\n" + "\n".join("- " + l for l in lines)


def file_tree(idx: RepoIndex, max_lines: int = 220) -> str:
    paths = sorted(idx.files)
    if len(paths) <= max_lines:
        return "\n".join(paths)
    # Collapse deep paths into directories with counts
    dirs: dict[str, int] = {}
    for p in paths:
        parts = p.split("/")
        key = "/".join(parts[:3]) + ("/..." if len(parts) > 3 else "")
        dirs[key] = dirs.get(key, 0) + 1
    out = [f"{k} ({v} files)" if k.endswith("...") else k for k, v in dirs.items()]
    return "\n".join(out[:max_lines]) + (f"\n... ({len(out) - max_lines} more)" if len(out) > max_lines else "")


# ------------------------------------------------------------- verification

_CITE_RX = re.compile(r"\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]")
# GPT-OSS models sometimes cite in their native format, e.g. 【1†L7-L13】 or [2†source]; normalise to [n].
_NATIVE_CITE_RX = re.compile(r"[【\[]\s*(\d{1,2})\s*(?:†[^】\]\n]{0,40})?[】]|\[\s*(\d{1,2})\s*†[^\]\n]{0,40}\]")
_TICK_RX = re.compile(r"(?<!`)`([^`\n]{2,80})`(?!`)")
# file:line references, e.g. `app/auth.py:41`, app/auth.py:41-58, auth.py#L41, "lines 41-58 of app/auth.py"
_LINEREF_RX = re.compile(r"([\w./-]+\.[A-Za-z]{1,8})(?::|#L)(\d{1,6})(?:\s*[-–]\s*L?(\d{1,6}))?")
_LINES_OF_RX = re.compile(r"\blines?\s+(\d{1,6})(?:\s*(?:-|–|to|and)\s*(\d{1,6}))?\s+(?:of|in)\s+`?([\w./-]+\.[A-Za-z]{1,8})`?", re.I)
_LINE_SUFFIX_RX = re.compile(r"(?::|#L)\d+(?:\s*[-–]\s*L?\d+)?$")


def _resolve_path(idx: RepoIndex, ref: str) -> str | None:
    ref = ref.strip("./")
    if ref in idx.files:
        return ref
    hits = [p for p in idx.files if p.endswith("/" + ref) or posixpath.basename(p) == ref]
    return hits[0] if len(hits) == 1 else None


_DOC_PATH_RX = re.compile(r"(^|/)(readme[^/]*|docs?/.*|[^/]+\.(md|rst|txt|adoc))$", re.I)
_SECTION_RX = re.compile(r"^\s*(?:#+\s*)?\*{0,2}(documented|inferred from code|could not determine|where to look)\b", re.I)


def _check_documented(text: str, valid: dict) -> list[str]:
    """Statements labelled "Documented" must be backed by documentation, not by code."""
    section, code_cited = None, []
    for line in text.split("\n"):
        m = _SECTION_RX.match(line)
        if m:
            section = m.group(1).lower()
        if section != "documented":
            continue
        for grp in _CITE_RX.findall(line):
            for n in re.split(r"\s*,\s*", grp):
                src = valid.get(int(n))
                if src and not _DOC_PATH_RX.search(src.path):
                    code_cited.append(src.path)
    if code_cited:
        files = ", ".join(f"`{p}`" for p in dict.fromkeys(code_cited))
        return [f"Some statements under \"Documented\" cite code ({files}), not documentation. Treat them as inferred from code."]
    return []


def check_line_refs(text: str, sources: list, idx: RepoIndex) -> list[str]:
    """Warn about file:line references that don't exist or that point outside the code the model was shown."""
    refs = [(m.group(1), int(m.group(2)), int(m.group(3) or m.group(2))) for m in _LINEREF_RX.finditer(text)]
    refs += [(m.group(3), int(m.group(1)), int(m.group(2) or m.group(1))) for m in _LINES_OF_RX.finditer(text)]
    missing, unseen = [], []
    for ref, a, b in dict.fromkeys(refs):
        a, b = min(a, b), max(a, b)
        path = _resolve_path(idx, ref)
        if not path:
            continue  # unknown files are reported by the path check
        total = idx.files[path]["content"].count("\n") + 1
        label = f"{ref}:{a}" + (f"-{b}" if b != a else "")
        if a > total:
            missing.append(f"`{label}` ({path} has {total} lines)")
        elif not any(src.path == path and src.start <= b and a <= src.end for src in sources):
            unseen.append(f"`{label}`")
    out = []
    if missing:
        out.append("Points to lines that don't exist: " + ", ".join(missing[:6]))
    if unseen:
        out.append("Refers to lines that were not among the sources given to the model, so they are unverified: "
                   + ", ".join(unseen[:6]))
    return out


def _attribute(text: str, sources: list[Source]) -> tuple[str, int, int]:
    """For statements the model left uncited, attach the source whose content
    supports them best (lexical overlap of distinctive terms). Only strong matches
    are attached; the rest are counted as unsupported. Returns (text, claims, unsupported)."""
    if not sources:
        return text, 0, 0
    src_tokens = [set(tokenize(s.text + " " + s.path.replace("/", " "))) for s in sources]
    # document frequency across sources, so terms present everywhere don't count
    df: dict[str, int] = {}
    for toks in src_tokens:
        for t in toks:
            df[t] = df.get(t, 0) + 1
    out, claims, unsupported, in_code = [], 0, 0, False
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            out.append(line)
            continue
        is_claim = (not in_code and len(stripped) > 40 and not stripped.startswith(("#", "|", ">"))
                    and not stripped.lower().startswith(("**in short", "**where to look")))
        if not is_claim:
            out.append(line)
            continue
        claims += 1
        if _CITE_RX.search(line):
            out.append(line)
            continue
        toks = {t for t in tokenize(stripped) if len(t) > 2}
        best, best_score = None, 0.0
        for i, st in enumerate(src_tokens):
            shared = [t for t in toks & st if df.get(t, 0) < max(2, len(sources))]
            score = len(shared) + 0.0
            if score > best_score:
                best, best_score = i, score
        if best is not None and best_score >= 3 and best_score / max(len(toks), 1) >= 0.25:
            line = line.rstrip() + f" [{sources[best].n}]"
        else:
            unsupported += 1
        out.append(line)
    return "\n".join(out), claims, unsupported


def verify(text: str, sources: list[Source], idx: RepoIndex) -> tuple[str, list[dict], list[str]]:
    """Return (clean_text, used_citations, warnings)."""
    valid = {s.n: s for s in sources}
    used: dict[int, Source] = {}
    invented: list[int] = []

    def fix(m: re.Match) -> str:
        nums = [int(x) for x in re.split(r"\s*,\s*", m.group(1))]
        good = [n for n in nums if n in valid]
        invented.extend(n for n in nums if n not in valid)
        for n in good:
            used[n] = valid[n]
        return "".join(f"[{n}]" for n in good) or "\x00"

    text = _NATIVE_CITE_RX.sub(lambda m: f"[{m.group(1) or m.group(2)}]", text)
    clean = _CITE_RX.sub(fix, text)            # drop citations to sources that don't exist
    clean = re.sub(r"[ \t]*\x00", "", clean)    # ...without leaving "word ." behind
    clean, claims, unsupported = _attribute(clean, sources)
    clean = _CITE_RX.sub(fix, clean)           # register auto-attributed citations
    warnings: list[str] = []
    if invented:
        nums = ", ".join(f"[{n}]" for n in sorted(set(invented)))
        warnings.append(f"Removed citations to sources that were never provided ({nums}). The statements they were attached "
                        "to are only cited if another source supports them.")
    if claims and unsupported / claims > 0.4:
        warnings.append(f"{unsupported} of {claims} statements could not be matched to a source in the codebase. "
                        "Treat uncited statements as unverified.")

    # Unverifiable code references
    corpus_paths = set(idx.files)
    basenames = {posixpath.basename(p) for p in corpus_paths}
    dirs = {"/".join(p.split("/")[:i]) for p in corpus_paths for i in range(1, p.count("/") + 1)}  # every folder level
    unverified = []
    for tok in dict.fromkeys(_TICK_RX.findall(clean)):
        t = _LINE_SUFFIX_RX.sub("", tok.strip().rstrip("()").strip("/"))  # line numbers are checked separately
        if " " in t or not t:
            continue
        looks_path = "/" in t or posixpath.splitext(t)[1].lower() in _FILE_EXTS  # `g.get` is a call, not a file
        looks_ident = re.search(r"[a-z][A-Z]|_|\.", t) and re.fullmatch(r"[\w.$:]+", t)
        if looks_path:
            if "*" in t:  # a glob such as `app/models/*.py` is fine when it matches real files
                if not any(fnmatch.fnmatchcase(p, t) for p in corpus_paths):
                    unverified.append(tok)
            elif t not in corpus_paths and posixpath.basename(t) not in basenames and t not in dirs:
                unverified.append(tok)
        elif looks_ident:
            last = re.split(r"[.:]+", t)[-1]
            if not any(last in f["content"] for f in idx.files.values()):
                unverified.append(tok)
    if unverified:
        warnings.append("Not found in the codebase (treat as unverified): " + ", ".join(f"`{u}`" for u in unverified[:8]))
    warnings.extend(check_line_refs(clean, sources, idx))
    warnings.extend(_check_documented(clean, valid))
    if sources and not used:
        warnings.append("This answer contains no citations to the codebase, so it could not be verified.")

    cits = [used[n].as_dict() for n in sorted(used)]
    return clean, cits, warnings


# ------------------------------------------------------------- generation

def _messages(system: str, context: str, history: list[dict], question: str) -> list[dict]:
    msgs = [{"role": "system", "content": system}]
    for h in history[-6:]:
        msgs.append({"role": h["role"], "content": h["content"][:2000]})
    msgs.append({"role": "user", "content": f"{context}\n\nQUESTION: {question}\n\n"
                 "Remember: end every statement about this repository with its source number, like [1]. "
                 "If the sources do not contain the answer, say so instead of guessing."})
    return msgs


def generate_grounded(system: str, context: str, question: str, sources: list[Source], idx: RepoIndex,
                      history: list[dict] | None = None) -> Iterator[dict]:
    """Yields {'type': 'token'|'done', ...}"""
    buf = []
    for piece in llm.stream_chat(_messages(system, context, history or [], question)):
        buf.append(piece)
        yield {"type": "token", "text": piece}
    clean, cits, warns = verify("".join(buf), sources, idx)
    yield {"type": "done", "content": clean, "citations": cits, "warnings": warns}


def repo_level_evidence(project: Project, idx: RepoIndex, question: str) -> tuple[list[Chunk], str]:
    """Evidence + verified repository map for broad questions about purpose, users, domain or features."""
    budget = get_settings().context_chars
    chunks = repomap.repo_level_chunks(idx, (project.stats or {}).get("entry_points", []), question, budget)
    if tokenize(question):  # specific words in a broad question ("...rent payments?") still get keyword hits
        used = sum(len(c.text) + 80 for c in chunks)
        for c in retrieve(idx, question, k=4)[:3]:
            if used + len(c.text) + 80 > budget or len(chunks) >= 14:
                break
            if not any(o.path == c.path and not (c.end < o.start or c.start > o.end) for o in chunks):
                chunks.append(c)
                used += len(c.text) + 80
    facts = "" if project.kind == "readme" else "\n\n" + repomap.repo_map(idx)
    return chunks, facts


def answer(project: Project, question: str, history: list[dict], level: str = "balanced") -> Iterator[dict]:
    idx = get_index(project.id)
    q_tokens = tokenize(question)
    # Broad questions ("Who is it for?") have no searchable words: gather evidence across the repo instead of
    # letting a stray token or the previous question decide what the model sees.
    repo_level = repomap.is_repo_level(question) or (not q_tokens and not history)
    repo_facts = note = ""
    if repo_level:
        chunks, repo_facts = repo_level_evidence(project, idx, question)
        note = "\n\n" + prompts.REPO_LEVEL_NOTE
    else:
        prev_user = " ".join(h["content"] for h in history[-4:] if h["role"] == "user")
        chunks = retrieve(idx, question, extra_query=prev_user[-300:] if len(q_tokens) < 4 else "")
    if not chunks:
        chunks = readme_chunks(idx)

    impact_block = ""
    if project.kind == "git" and IMPACT_RX.search(question):
        from app.services.impact import analyze_targets, resolve_targets

        targets = resolve_targets(idx, question)
        if targets:
            report = analyze_targets(project, idx, targets)
            impact_block = "\n\nDEPENDENCY ANALYSIS (static, verified):\n" + report["summary_text"]
            yield {"type": "impact", "report": report["public"]}

    sources = to_sources(project, chunks)
    yield {"type": "sources", "sources": [s.as_dict() for s in sources]}
    system = prompts.ANSWER_SYSTEM.format(
        name=project.name, rules=prompts.GROUNDING_RULES, level=prompts.LEVELS.get(level, prompts.LEVELS["balanced"]))
    context = project_facts(project, idx) + repo_facts + impact_block + "\n\n" + format_sources(sources) + note
    yield from generate_grounded(system, context, question, sources, idx, history)
