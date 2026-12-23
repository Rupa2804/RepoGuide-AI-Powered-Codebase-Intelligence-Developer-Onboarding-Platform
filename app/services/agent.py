"""The RepoGuide agent: retrieve evidence -> generate grounded answer -> verify.

Pipeline for every answer
1. Route: find files / symbols the question names explicitly, and detect
   change-impact questions (handled by static analysis first).
2. Retrieve: BM25 over code-aware chunks, merged with the explicit hits.
3. Generate: the local LLM answers using numbered sources only.
4. Verify: citations that point to non-existent sources are removed, and
   backticked paths/identifiers that do not exist in the repo are flagged.
"""
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass

from app import prompts
from app.config import get_settings
from app.models import Project
from app.services import llm
from app.services.index import Chunk, RepoIndex, get_index, tokenize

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

    def fix(m: re.Match) -> str:
        nums = [int(x) for x in re.split(r"\s*,\s*", m.group(1))]
        good = [n for n in nums if n in valid]
        for n in good:
            used[n] = valid[n]
        return "".join(f"[{n}]" for n in good)

    text = _NATIVE_CITE_RX.sub(lambda m: f"[{m.group(1) or m.group(2)}]", text)
    clean = _CITE_RX.sub(fix, text)            # drop citations to sources that don't exist
    clean, claims, unsupported = _attribute(clean, sources)
    clean = _CITE_RX.sub(fix, clean)           # register auto-attributed citations
    warnings: list[str] = []
    if claims and unsupported / claims > 0.4:
        warnings.append(f"{unsupported} of {claims} statements could not be matched to a source in the codebase. "
                        "Treat uncited statements as unverified.")

    # Unverifiable code references
    corpus_paths = set(idx.files)
    basenames = {posixpath.basename(p) for p in corpus_paths}
    dirs = {posixpath.dirname(p) for p in corpus_paths} | {p.split("/")[0] for p in corpus_paths}
    unverified = []
    for tok in dict.fromkeys(_TICK_RX.findall(clean)):
        t = tok.strip().rstrip("()").strip("/")
        if " " in t or not t:
            continue
        looks_path = "/" in t or re.search(r"\.[a-z]{1,5}$", t)
        looks_ident = re.search(r"[a-z][A-Z]|_|\.", t) and re.fullmatch(r"[\w.$:]+", t)
        if looks_path:
            if t not in corpus_paths and posixpath.basename(t) not in basenames and t not in dirs:
                unverified.append(tok)
        elif looks_ident:
            last = re.split(r"[.:]+", t)[-1]
            if not any(last in f["content"] for f in idx.files.values()):
                unverified.append(tok)
    if unverified:
        warnings.append("Not found in the codebase (treat as unverified): " + ", ".join(f"`{u}`" for u in unverified[:8]))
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


def answer(project: Project, question: str, history: list[dict], level: str = "balanced") -> Iterator[dict]:
    idx = get_index(project.id)
    prev_user = " ".join(h["content"] for h in history[-4:] if h["role"] == "user")
    chunks = retrieve(idx, question, extra_query=prev_user[-300:] if len(tokenize(question)) < 4 else "")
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
    context = project_facts(project, idx) + impact_block + "\n\n" + format_sources(sources)
    yield from generate_grounded(system, context, question, sources, idx, history)
