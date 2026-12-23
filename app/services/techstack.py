"""Deterministic tech-stack detection.

Every detected technology carries `evidence` (file + line) so the UI can show
proof. No LLM is involved, so nothing here can be hallucinated.
"""
import json
import re
from collections import Counter
from pathlib import PurePosixPath

from app.services.languages import CODE_LANGS

# package name (lowercase) -> (display name, category)
KNOWN = {
    # Python
    "fastapi": ("FastAPI", "Backend framework"), "django": ("Django", "Backend framework"),
    "flask": ("Flask", "Backend framework"), "starlette": ("Starlette", "Backend framework"),
    "tornado": ("Tornado", "Backend framework"), "aiohttp": ("aiohttp", "Backend framework"),
    "sqlalchemy": ("SQLAlchemy", "ORM / database"), "psycopg2": ("PostgreSQL driver", "ORM / database"),
    "psycopg": ("PostgreSQL driver", "ORM / database"), "pymongo": ("MongoDB driver", "ORM / database"),
    "redis": ("Redis", "Cache / queue"), "celery": ("Celery", "Cache / queue"),
    "pydantic": ("Pydantic", "Validation"), "pytest": ("pytest", "Testing"),
    "torch": ("PyTorch", "ML / AI"), "tensorflow": ("TensorFlow", "ML / AI"), "keras": ("Keras", "ML / AI"),
    "scikit-learn": ("scikit-learn", "ML / AI"), "sklearn": ("scikit-learn", "ML / AI"),
    "transformers": ("Hugging Face Transformers", "ML / AI"), "langchain": ("LangChain", "ML / AI"),
    "openai": ("OpenAI SDK", "ML / AI"), "anthropic": ("Anthropic SDK", "ML / AI"), "ollama": ("Ollama", "ML / AI"),
    "numpy": ("NumPy", "Data"), "pandas": ("pandas", "Data"), "streamlit": ("Streamlit", "Frontend / UI"),
    "gradio": ("Gradio", "Frontend / UI"), "uvicorn": ("Uvicorn", "Server"), "gunicorn": ("Gunicorn", "Server"),
    # JS / TS
    "react": ("React", "Frontend / UI"), "next": ("Next.js", "Frontend / UI"), "vue": ("Vue", "Frontend / UI"),
    "nuxt": ("Nuxt", "Frontend / UI"), "svelte": ("Svelte", "Frontend / UI"), "@angular/core": ("Angular", "Frontend / UI"),
    "tailwindcss": ("Tailwind CSS", "Styling"), "express": ("Express", "Backend framework"),
    "@nestjs/core": ("NestJS", "Backend framework"), "fastify": ("Fastify", "Backend framework"),
    "koa": ("Koa", "Backend framework"), "prisma": ("Prisma", "ORM / database"), "@prisma/client": ("Prisma", "ORM / database"),
    "drizzle-orm": ("Drizzle ORM", "ORM / database"), "mongoose": ("Mongoose", "ORM / database"),
    "typeorm": ("TypeORM", "ORM / database"), "sequelize": ("Sequelize", "ORM / database"),
    "jest": ("Jest", "Testing"), "vitest": ("Vitest", "Testing"), "vite": ("Vite", "Build tool"),
    "webpack": ("webpack", "Build tool"), "typescript": ("TypeScript", "Language"),
    "electron": ("Electron", "Desktop"), "react-native": ("React Native", "Mobile"),
    "socket.io": ("Socket.IO", "Realtime"), "graphql": ("GraphQL", "API"),
    # JVM / others
    "spring-boot-starter-web": ("Spring Boot", "Backend framework"), "spring-boot": ("Spring Boot", "Backend framework"),
    "github.com/gin-gonic/gin": ("Gin", "Backend framework"), "github.com/gofiber/fiber": ("Fiber", "Backend framework"),
    "actix-web": ("Actix Web", "Backend framework"), "axum": ("Axum", "Backend framework"),
    "tokio": ("Tokio", "Async runtime"), "rails": ("Ruby on Rails", "Backend framework"),
    "laravel/framework": ("Laravel", "Backend framework"),
}

MANIFESTS = {
    "requirements.txt": "Python (pip)", "pyproject.toml": "Python", "setup.py": "Python", "Pipfile": "Python (pipenv)",
    "package.json": "Node.js (npm)", "go.mod": "Go modules", "Cargo.toml": "Rust (Cargo)", "pom.xml": "Java (Maven)",
    "build.gradle": "JVM (Gradle)", "build.gradle.kts": "JVM (Gradle)", "Gemfile": "Ruby (Bundler)",
    "composer.json": "PHP (Composer)", "pubspec.yaml": "Dart / Flutter", "mix.exs": "Elixir (Mix)",
    "CMakeLists.txt": "C/C++ (CMake)",
}
INFRA = {
    "Dockerfile": ("Docker", "Infrastructure"), "docker-compose.yml": ("Docker Compose", "Infrastructure"),
    "docker-compose.yaml": ("Docker Compose", "Infrastructure"), "compose.yaml": ("Docker Compose", "Infrastructure"),
    "Makefile": ("Make", "Build tool"),
    "vercel.json": ("Vercel", "Deployment"), "netlify.toml": ("Netlify", "Deployment"), "Procfile": ("Heroku-style Procfile", "Deployment"),
}


def _line_of(text: str, needle: str) -> int:
    for i, line in enumerate(text.split("\n"), 1):
        if needle in line.lower():
            return i
    return 1


def _deps_from_manifest(path: str, text: str) -> list[str]:
    name = PurePosixPath(path).name
    low = text.lower()
    if name == "package.json":
        try:
            data = json.loads(text)
            return [d.lower() for k in ("dependencies", "devDependencies", "peerDependencies") for d in (data.get(k) or {})]
        except (ValueError, AttributeError):
            return []
    if name in ("requirements.txt", "Pipfile") or name.startswith("requirements"):
        return [re.split(r"[<>=!~\[;\s]", l.strip(), maxsplit=1)[0].lower() for l in text.splitlines()
                if l.strip() and not l.strip().startswith(("#", "-"))]
    if name in ("pyproject.toml", "setup.py", "Cargo.toml", "go.mod", "Gemfile", "composer.json", "pom.xml",
                "build.gradle", "build.gradle.kts", "pubspec.yaml", "mix.exs"):
        return [k for k in KNOWN if re.search(r"(?<![\w-])" + re.escape(k) + r"(?![\w-])", low)]
    return []


def detect(files: list[dict]) -> tuple[list[dict], dict]:
    """files: [{path, language, content}] -> (tech_stack, language_breakdown)"""
    langs: Counter = Counter()
    for f in files:
        if f["language"] in CODE_LANGS:
            langs[f["language"]] += f["content"].count("\n") + 1
    stack: dict[str, dict] = {}

    def add(name, category, path, line):
        if name not in stack:
            stack[name] = {"name": name, "category": category, "evidence": {"path": path, "line": line}}

    total = sum(langs.values()) or 1
    for lang, n in langs.most_common(6):
        if n / total >= 0.02:
            add(lang, "Language", next(f["path"] for f in files if f["language"] == lang), 1)

    for f in files:
        p = f["path"]
        name = PurePosixPath(p).name
        depth = p.count("/")
        if name in MANIFESTS or name.startswith("requirements") and name.endswith(".txt"):
            if depth <= 2:
                add(MANIFESTS.get(name, "Python (pip)"), "Package manager", p, 1)
            for dep in _deps_from_manifest(p, f["content"]):
                if dep in KNOWN:
                    disp, cat = KNOWN[dep]
                    add(disp, cat, p, _line_of(f["content"], dep))
        if name in INFRA and depth <= 1:
            add(*INFRA[name], p, 1)
        if p.startswith(".github/workflows/"):
            add("GitHub Actions", "CI/CD", p, 1)
        if p.endswith(".tf"):
            add("Terraform", "Infrastructure", p, 1)
        if name in ("k8s.yaml", "deployment.yaml") or "/k8s/" in p or "kubernetes" in p:
            add("Kubernetes", "Infrastructure", p, 1)
    order = ["Language", "Package manager", "Backend framework", "Frontend / UI", "Server", "ORM / database",
             "Cache / queue", "ML / AI", "Data", "Validation", "API", "Realtime", "Styling", "Build tool",
             "Testing", "Infrastructure", "CI/CD", "Deployment"]
    items = sorted(stack.values(), key=lambda s: order.index(s["category"]) if s["category"] in order else 99)
    breakdown = {k: round(v * 100 / total, 1) for k, v in langs.most_common(10)}
    return items, breakdown


ENTRY_NAMES = {"main.py", "app.py", "manage.py", "server.py", "wsgi.py", "asgi.py", "__main__.py", "cli.py",
               "index.js", "index.ts", "main.js", "main.ts", "server.js", "server.ts", "app.js", "app.ts",
               "main.go", "main.rs", "lib.rs", "Main.java", "Application.java", "Program.cs", "main.c", "main.cpp",
               "main.dart", "index.php", "config.ru", "main.tsx", "App.tsx", "App.jsx", "App.vue"}


_MAIN_RX = re.compile(r"""^if\s+__name__\s*==\s*['"]__main__['"]""", re.M)


def entry_points(files: list[dict]) -> list[str]:
    hits = []
    for f in files:
        name = PurePosixPath(f["path"]).name
        if name in ENTRY_NAMES or (f["language"] == "Python" and _MAIN_RX.search(f["content"])):
            hits.append(f["path"])
    if not hits:  # libraries: the public package surface is the entry point
        hits = [f["path"] for f in files if PurePosixPath(f["path"]).name in ("__init__.py", "index.ts", "index.js", "lib.rs", "mod.go")
                and f["path"].count("/") <= 2 and not re.search(r"(^|/)(tests?|docs?|examples?)/", f["path"])]
    hits.sort(key=lambda p: (p.count("/"), p))
    return hits[:12]
