# RepoGuide

RepoGuide is an AI agent that explains software projects. Give it a **public git URL** or a **README.md**, then ask questions the way you would ask a senior teammate. Every answer cites the files and line numbers it relies on, and anything it cannot verify in the code is flagged.

Built with FastAPI + PostgreSQL. Answers come from [Groq](https://groq.com)-hosted models (`openai/gpt-oss-120b`, falling back to `openai/gpt-oss-20b`), or optionally a local model through [Ollama](https://ollama.com).

## Features

| Feature | How it works |
|---|---|
| **Chat with citations** | ChatGPT-style threads. Each answer comes from retrieved code chunks; `[n]` markers open the exact lines. |
| **Answer verification** | Citations to sources that don't exist are removed, uncited statements are matched to sources by term overlap, and backticked paths or identifiers missing from the repo are flagged as unverified. |
| **Architecture diagram** | gitdiagram-style Mermaid flowchart: grouped subgraphs, colour-coded component types, clickable nodes. The model proposes a JSON spec; RepoGuide validates every path and renders the Mermaid itself. |
| **Dependency graph** | Built from real import statements, resolved to files (Python, JS/TS, Go, Rust, Java/Kotlin/C#, C/C++, Ruby, PHP, Dart, Lua, Elixir, shell…). No LLM involved. |
| **Change impact analysis** | Reverse-dependency BFS + word-boundary symbol references → affected files, tests to run, risk level, and an AI-written safe-change checklist. |
| **Developer onboarding** | A reading path (README → manifest → entry points → most-imported files) with progress tracking, plus a generated guide. |
| **Simple / Balanced / Expert** | One switch changes how every answer is pitched: fresher-friendly or concise and technical. |
| **Retention** | Projects, chats and messages are deleted automatically 7 days after last use (configurable). |

## Requirements

- Python 3.10+
- PostgreSQL 13+
- A [Groq API key](https://console.groq.com/keys), or [Ollama](https://ollama.com) with a code model for fully local use
- `git` on your PATH

## Setup

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Create the database
psql -U postgres -c "CREATE DATABASE repoguide;"

# 3. Configure
cp .env.example .env        # then set DATABASE_URL (password) and GROQ_API_KEY

# 4. Run
uvicorn app.main:app --reload
```

Open http://localhost:8000 for the landing page and http://localhost:8000/app for the app. Tables are created automatically on first start.

### Choosing a model

| Setup | Settings |
|---|---|
| **Groq (default)** | `LLM_PROVIDER=groq`, `LLM_MODEL=openai/gpt-oss-120b`, `LLM_FALLBACK_MODEL=openai/gpt-oss-20b`. Answers in seconds. |
| Groq, alternative to evaluate | `LLM_MODEL=qwen/qwen3.8-27b` (preview; JSON output is best-effort rather than strict) |
| Fully local | `LLM_PROVIDER=ollama`, `OLLAMA_MODEL=qwen2.5-coder:7b`, `CONTEXT_CHARS=12000`. Slow on a CPU (~3–5 min per answer). |

With Groq, repository code and questions are sent to Groq's API. If you hit Groq rate limits, lower `CONTEXT_CHARS`.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@localhost:5432/repoguide` | SQLAlchemy URL |
| `LLM_PROVIDER` | `groq` | `groq` or `ollama` |
| `GROQ_API_KEY` | (empty) | Groq API key |
| `LLM_MODEL` | `openai/gpt-oss-120b` | Primary Groq model |
| `LLM_FALLBACK_MODEL` | `openai/gpt-oss-20b` | Used on rate limits, server errors or timeouts |
| `LLM_REASONING_EFFORT` | `medium` | `low` / `medium` / `high` for GPT-OSS models |
| `LLM_MAX_TOKENS` | `6000` | Max tokens per answer, including hidden reasoning |
| `CONTEXT_CHARS` | `30000` | Source code characters sent per question |
| `OLLAMA_URL` / `OLLAMA_MODEL` | `http://localhost:11434` / `qwen2.5-coder:7b` | Local model (when `LLM_PROVIDER=ollama`) |
| `OLLAMA_NUM_CTX` / `OLLAMA_NUM_PREDICT` | `8192` / `1200` | Ollama context window and answer length |
| `RETENTION_DAYS` | `7` | Days of inactivity before a project is deleted |
| `MAX_FILES` / `MAX_FILE_BYTES` / `MAX_TOTAL_BYTES` | `4000` / `300000` / `60000000` | Ingestion limits |

## How it works

```
 git URL ──► shallow clone (no hooks, no symlinks, public only)
                │
                ▼
        walk text files ──► symbols + imports (Python AST, regex for 30+ languages)
                │                         │
                ▼                         ▼
          PostgreSQL ◄── tech stack (manifests)   dependency graph (resolved imports)
                │
   question ──► BM25 over code-aware chunks + files/symbols named in the question
                │
                ▼
        LLM (Groq, or local Ollama) with numbered sources + verified project facts
                │
                ▼
        verify: drop invalid citations, attribute uncited claims, flag unknown identifiers
                │
                ▼
        streamed answer with clickable citations
```

The clone is deleted right after files are stored; repository code is never executed.

## Project structure

```
app/
  main.py              FastAPI app, anonymous identity cookie, cleanup task
  config.py            settings (.env)
  db.py  models.py     SQLAlchemy engine and models (Project, File, Chat, Message)
  schemas.py  deps.py  request bodies, shared dependencies, SSE helper
  prompts.py           all LLM prompts
  routers/
    pages.py           landing page and app shell
    projects.py        create/list/delete projects, files, diagrams, impact, onboarding
    chat.py            chat threads and streamed answers
  services/
    ingest.py          safe clone + file walk
    languages.py       language detection, symbol and import extraction
    index.py           code-aware chunking + BM25 search
    techstack.py       manifest-based stack detection, entry points
    depgraph.py        import resolution, dependents, centrality
    agent.py           retrieval, grounded generation, verification
    impact.py          change impact analysis
    diagram.py         architecture + dependency diagrams (Mermaid)
    pipeline.py        background ingest, overview, onboarding
    llm.py             Groq / Ollama client with model fallback
    cleanup.py         retention job
  templates/           landing.html, app.html
  static/              css/style.css, js/{app,views,render,diagram,api}.js
```

## Privacy and limits

- Only **public** repositories over http(s) are accepted; private network hosts are rejected.
- Each browser gets an anonymous id cookie and only sees its own projects. There are no accounts.
- With Groq, repository code and your questions are sent to Groq's API; use `LLM_PROVIDER=ollama` to keep everything local.
- Answers are only as good as the model. RepoGuide reduces hallucination with grounding and verification, but always check the cited lines for important decisions.
