"""Code-aware chunking + BM25 search.

Chunks follow symbol boundaries (functions/classes/headings) where possible so a
citation usually points at one whole definition. The tokenizer splits
camelCase / snake_case so `getUserById` also matches "get user by id".
"""
import math
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field

from sqlalchemy import select

from app.db import SessionLocal
from app.models import File

MAX_CHUNK = 70
MIN_CHUNK = 15

STOPWORDS = set("""a an the is are was were be been being of to in on for with by at from as and or not no
this that these those it its into how what where when which who whom why does do did done can could should
would will shall may might must i you he she we they me my your our their there here about over under
than then so such any all some each every other more most very just also only please explain tell show
give me us repo repository project code codebase file files work works working use used using""".split())

_TOKEN_RX = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_CAMEL_RX = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def tokenize(text: str) -> list[str]:
    out = []
    for tok in _TOKEN_RX.findall(text):
        low = tok.lower()
        if len(low) > 1 and low not in STOPWORDS:
            out.append(low)
        parts = [p.lower() for p in _CAMEL_RX.findall(tok.replace("_", " ")) if len(p) > 1]
        if len(parts) > 1:
            out.extend(p for p in parts if p not in STOPWORDS)
    return out


@dataclass
class Chunk:
    path: str
    language: str
    start: int
    end: int
    text: str
    symbols: list[str] = field(default_factory=list)


def chunk_file(path: str, language: str, content: str, symbols: list[dict]) -> list[Chunk]:
    lines = content.split("\n")
    n = len(lines)
    if n == 0:
        return []
    boundaries = sorted({s["line"] for s in symbols if 1 <= s.get("line", 0) <= n})
    bset = set(boundaries)
    chunks: list[Chunk] = []
    start = 1
    for ln in range(2, n + 2):
        size = ln - start
        at_boundary = ln in bset and size >= MIN_CHUNK
        if ln == n + 1 or at_boundary or size >= MAX_CHUNK:
            end = ln - 1
            text = "\n".join(lines[start - 1:end])
            if text.strip():
                names = [s["name"] for s in symbols if start <= s.get("line", 0) <= end]
                chunks.append(Chunk(path, language, start, end, text, names))
            start = ln
    return chunks


class BM25Index:
    k1, b = 1.4, 0.75

    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self.docs: list[Counter] = []
        df: Counter = Counter()
        for c in chunks:
            # path and symbol names are weighted up by repetition
            toks = tokenize(c.text) + tokenize(c.path.replace("/", " ")) * 3 + tokenize(" ".join(c.symbols)) * 2
            tf = Counter(toks)
            self.docs.append(tf)
            df.update(tf.keys())
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 8) -> list[tuple[Chunk, float]]:
        q = list(dict.fromkeys(tokenize(query)))
        if not q:
            return []
        scores = []
        for i, tf in enumerate(self.docs):
            s = 0.0
            dl = self.lengths[i] or 1
            for t in q:
                f = tf.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            if s > 0:
                scores.append((s, i))
        scores.sort(reverse=True)
        return [(self.chunks[i], s) for s, i in scores[:k]]


@dataclass
class RepoIndex:
    bm25: BM25Index
    files: dict[str, dict]                 # path -> {language, content, symbols, imports}
    symbols: dict[str, list[tuple[str, int]]]  # name -> [(path, line)]

    def file_lines(self, path: str, start: int, end: int) -> str:
        f = self.files.get(path)
        if not f:
            return ""
        return "\n".join(f["content"].split("\n")[start - 1:end])


_cache: "OrderedDict[str, RepoIndex]" = OrderedDict()
_lock = threading.Lock()
_CACHE_SIZE = 8


def build_index(project_id: str) -> RepoIndex:
    with SessionLocal() as db:
        rows = db.execute(
            select(File.path, File.language, File.content, File.symbols, File.imports)
            .where(File.project_id == project_id)
        ).all()
    return index_from_rows(rows)


def index_from_rows(rows) -> RepoIndex:
    """Build an index from (path, language, content, symbols, imports) rows. Pure: no database access."""
    files, chunks, symtab = {}, [], {}
    for path, lang, content, syms, imps in rows:
        files[path] = {"language": lang, "content": content, "symbols": syms or [], "imports": imps or []}
        chunks.extend(chunk_file(path, lang, content, syms or []))
        for s in syms or []:
            if s.get("kind") != "heading":
                symtab.setdefault(s["name"], []).append((path, s["line"]))
    return RepoIndex(BM25Index(chunks), files, symtab)


def get_index(project_id: str) -> RepoIndex:
    with _lock:
        if project_id in _cache:
            _cache.move_to_end(project_id)
            return _cache[project_id]
    idx = build_index(project_id)
    with _lock:
        _cache[project_id] = idx
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return idx


def drop_index(project_id: str) -> None:
    with _lock:
        _cache.pop(project_id, None)
