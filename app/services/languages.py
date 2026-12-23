"""Language detection plus lightweight symbol / import extraction.

Python is parsed with the real `ast` module. Every other language uses
line-anchored regexes: good enough to find definitions and imports in
practically any mainstream language without per-language parsers.
Files in unknown languages are still indexed as plain text for search.
"""
import ast
import re
from pathlib import PurePosixPath

EXT_LANG = {
    ".py": "Python", ".pyi": "Python", ".ipynb": "Jupyter",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript",
    ".vue": "Vue", ".svelte": "Svelte", ".astro": "Astro",
    ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".scala": "Scala", ".groovy": "Groovy",
    ".go": "Go", ".rs": "Rust", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++",
    ".hpp": "C++", ".hh": "C++", ".cs": "C#", ".fs": "F#", ".vb": "Visual Basic",
    ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".m": "Objective-C", ".mm": "Objective-C",
    ".dart": "Dart", ".lua": "Lua", ".r": "R", ".jl": "Julia", ".pl": "Perl", ".pm": "Perl",
    ".ex": "Elixir", ".exs": "Elixir", ".erl": "Erlang", ".hs": "Haskell", ".clj": "Clojure",
    ".ml": "OCaml", ".zig": "Zig", ".nim": "Nim", ".sol": "Solidity", ".v": "V",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell", ".bat": "Batch",
    ".sql": "SQL", ".graphql": "GraphQL", ".gql": "GraphQL", ".proto": "Protobuf",
    ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".sass": "SCSS", ".less": "Less",
    ".md": "Markdown", ".mdx": "Markdown", ".rst": "reStructuredText", ".txt": "Text",
    ".json": "JSON", ".yaml": "YAML", ".yml": "YAML", ".toml": "TOML", ".ini": "INI", ".cfg": "INI",
    ".xml": "XML", ".gradle": "Gradle", ".tf": "Terraform", ".hcl": "HCL", ".cmake": "CMake",
    ".env.example": "Env",
}
NAME_LANG = {
    "dockerfile": "Dockerfile", "makefile": "Makefile", "gemfile": "Ruby", "rakefile": "Ruby",
    "procfile": "Procfile", "cmakelists.txt": "CMake", "jenkinsfile": "Groovy", "vagrantfile": "Ruby",
}

# Languages that are "code" (count toward language breakdown / dependency graph)
CODE_LANGS = {
    "Python", "JavaScript", "TypeScript", "Vue", "Svelte", "Astro", "Java", "Kotlin", "Scala",
    "Groovy", "Go", "Rust", "C", "C++", "C#", "F#", "Visual Basic", "Ruby", "PHP", "Swift",
    "Objective-C", "Dart", "Lua", "R", "Julia", "Perl", "Elixir", "Erlang", "Haskell", "Clojure",
    "OCaml", "Zig", "Nim", "Solidity", "V", "Shell", "PowerShell", "SQL",
}


def detect_language(path: str) -> str | None:
    p = PurePosixPath(path)
    name = p.name.lower()
    if name in NAME_LANG:
        return NAME_LANG[name]
    if name.startswith("dockerfile"):
        return "Dockerfile"
    if name.endswith(".env.example"):
        return "Env"
    return EXT_LANG.get(p.suffix.lower())


# ----------------------------------------------------------------- symbols

_DEF_PATTERNS: dict[str, list[tuple[str, str]]] = {
    "js": [
        (r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)", "function"),
        (r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", "class"),
        (r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", "function"),
        (r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)", "type"),
    ],
    "java": [
        (r"^\s*(?:public|private|protected|internal|abstract|final|static|sealed|open|data|partial|\s)*\s*(?:class|interface|enum|record|object|struct)\s+([A-Za-z_]\w*)", "class"),
        (r"^\s*(?:public|private|protected|internal|static|final|abstract|synchronized|override|virtual|async|\s)+[\w<>\[\],.? ]+\s+([A-Za-z_]\w*)\s*\([^;]*$", "method"),
        (r"^\s*(?:override\s+|private\s+|public\s+|suspend\s+|inline\s+)*fun\s+(?:<[^>]+>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)", "function"),
    ],
    "go": [
        (r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", "function"),
        (r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)", "type"),
    ],
    "rust": [
        (r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)", "function"),
        (r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type)\s+([A-Za-z_]\w*)", "type"),
        (r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?([A-Za-z_]\w*)", "impl"),
    ],
    "c": [
        (r"^(?:static\s+|inline\s+|extern\s+|virtual\s+)*[A-Za-z_][\w:<>*&\s]*?\s+\**([A-Za-z_][\w:~]*)\s*\([^;]*$", "function"),
        (r"^\s*(?:typedef\s+)?(?:struct|class|enum|union)\s+([A-Za-z_]\w*)", "type"),
    ],
    "ruby": [
        (r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)", "method"),
        (r"^\s*(?:class|module)\s+([A-Z][\w:]*)", "class"),
    ],
    "php": [
        (r"^\s*(?:public|private|protected|static|abstract|final|\s)*function\s+&?([A-Za-z_]\w*)", "function"),
        (r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)", "class"),
    ],
    "swift": [
        (r"^\s*(?:public\s+|private\s+|internal\s+|open\s+|static\s+|override\s+|@\w+\s+)*func\s+([A-Za-z_]\w*)", "function"),
        (r"^\s*(?:public\s+|private\s+|final\s+|open\s+)*(?:class|struct|enum|protocol|extension|actor)\s+([A-Za-z_]\w*)", "type"),
    ],
    "dart": [
        (r"^\s*(?:abstract\s+)?(?:class|mixin|enum|extension)\s+([A-Za-z_]\w*)", "class"),
        (r"^\s*(?:static\s+)?(?:Future<[^>]*>|void|[A-Z]\w*(?:<[^>]*>)?|int|double|bool|String)\s+([a-z_]\w*)\s*\(", "function"),
    ],
    "shell": [(r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\s*\)\s*\{", "function")],
    "elixir": [(r"^\s*def(?:p|macro)?\s+([a-z_]\w*[?!]?)", "function"), (r"^\s*defmodule\s+([\w.]+)", "module")],
    "lua": [(r"^\s*(?:local\s+)?function\s+([\w.:]+)", "function")],
    "sql": [(r"(?i)^\s*create\s+(?:or\s+replace\s+)?(?:table|view|function|procedure|index)\s+(?:if\s+not\s+exists\s+)?([\w.\"]+)", "table")],
    "markdown": [(r"^(#{1,4})\s+(.+)$", "heading")],
}
_LANG_FAMILY = {
    "JavaScript": "js", "TypeScript": "js", "Vue": "js", "Svelte": "js", "Astro": "js",
    "Java": "java", "Kotlin": "java", "Scala": "java", "C#": "java", "Groovy": "java",
    "Go": "go", "Rust": "rust", "C": "c", "C++": "c", "Objective-C": "c",
    "Ruby": "ruby", "PHP": "php", "Swift": "swift", "Dart": "dart", "Shell": "shell",
    "Elixir": "elixir", "Lua": "lua", "SQL": "sql", "Markdown": "markdown",
}
_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "new", "else", "sizeof", "elif", "when", "main"}
_COMPILED = {k: [(re.compile(p), kind) for p, kind in v] for k, v in _DEF_PATTERNS.items()}


def _python_symbols(text: str) -> tuple[list[dict], list[str]]:
    symbols, imports = [], []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return _regex_symbols(text, "Python"), _regex_imports(text, "Python")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append({"name": node.name, "kind": "function", "line": node.lineno, "end": getattr(node, "end_lineno", node.lineno)})
        elif isinstance(node, ast.ClassDef):
            symbols.append({"name": node.name, "kind": "class", "line": node.lineno, "end": getattr(node, "end_lineno", node.lineno)})
        elif isinstance(node, ast.Import):
            imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = "." * node.level + (node.module or "")
            imports.append(mod)
            # `from pkg import module` may refer to a submodule
            for a in node.names:
                if a.name != "*":
                    imports.append(f"{mod}.{a.name}" if mod and not mod.endswith(".") else f"{mod}{a.name}")
    symbols.sort(key=lambda s: s["line"])
    return symbols, imports


_PY_FALLBACK = [(re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)"), "function"), (re.compile(r"^\s*class\s+([A-Za-z_]\w*)"), "class")]


def _regex_symbols(text: str, language: str) -> list[dict]:
    fam = _LANG_FAMILY.get(language)
    patterns = _PY_FALLBACK if language == "Python" else _COMPILED.get(fam or "", [])
    if not patterns:
        return []
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if len(line) > 400:
            continue
        for rx, kind in patterns:
            m = rx.match(line)
            if m:
                name = m.group(m.lastindex or 1).strip()
                if kind == "heading":
                    name = m.group(2).strip()
                if name and name not in _KEYWORDS:
                    out.append({"name": name[:120], "kind": kind, "line": i})
                break
    return out


# ----------------------------------------------------------------- imports

_IMPORT_PATTERNS = {
    "Python": [r"^\s*import\s+([\w.]+)", r"^\s*from\s+([\w.]+)\s+import"],
    "js": [
        r"""^\s*import\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]""",
        r"""require\(\s*['"]([^'"]+)['"]\s*\)""",
        r"""^\s*export\s+[^'"]*?\s+from\s+['"]([^'"]+)['"]""",
        r"""import\(\s*['"]([^'"]+)['"]\s*\)""",
    ],
    "java": [r"^\s*import\s+(?:static\s+)?([\w.]+)", r"^\s*using\s+(?:static\s+)?([\w.]+)\s*;"],
    "go": [r"""^\s*import\s+(?:\w+\s+)?"([^"]+)\"""", r"""^\s+(?:\w+\s+)?"([^"]+)"\s*$"""],
    "rust": [r"^\s*(?:pub\s+)?use\s+([\w:]+)", r"^\s*(?:pub\s+)?mod\s+(\w+)\s*;"],
    "c": [r"""^\s*#\s*include\s+["<]([^">]+)[">]""", r"""^\s*#import\s+["<]([^">]+)[">]"""],
    "ruby": [r"""^\s*require(?:_relative)?\s+['"]([^'"]+)['"]"""],
    "php": [r"^\s*use\s+([\w\\]+)", r"""(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"]+)['"]"""],
    "swift": [r"^\s*import\s+(\w+)"],
    "dart": [r"""^\s*import\s+['"]([^'"]+)['"]"""],
    "shell": [r"""^\s*(?:source|\.)\s+['"]?([^\s'"]+)"""],
    "elixir": [r"^\s*(?:alias|import|use|require)\s+([\w.]+)"],
    "lua": [r"""require\s*\(?\s*['"]([^'"]+)['"]"""],
}
_IMPORT_COMPILED = {k: [re.compile(p) for p in v] for k, v in _IMPORT_PATTERNS.items()}


def _regex_imports(text: str, language: str) -> list[str]:
    key = "Python" if language == "Python" else _LANG_FAMILY.get(language)
    patterns = _IMPORT_COMPILED.get(key or "")
    if not patterns:
        return []
    out: list[str] = []
    in_go_block = False
    for line in text.splitlines():
        if len(line) > 400:
            continue
        if language == "Go":
            s = line.strip()
            if s.startswith("import ("):
                in_go_block = True
                continue
            if in_go_block and s == ")":
                in_go_block = False
                continue
            if not in_go_block and not s.startswith("import"):
                continue
        for rx in patterns:
            for m in rx.finditer(line):
                out.append(m.group(1))
    return list(dict.fromkeys(out))


def extract(text: str, language: str) -> tuple[list[dict], list[str]]:
    """Return (symbols, imports) for a file."""
    if language == "Python":
        return _python_symbols(text)
    return _regex_symbols(text, language), _regex_imports(text, language)
