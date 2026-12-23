"""Project endpoints: create (git / README), status, files, diagrams, impact, onboarding."""
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import db_status, get_db, session_scope
from app.deps import get_project, owner_id, sse
from app.models import File as FileRow
from app.models import Project
from app.schemas import GitProjectIn, ImpactIn
from app.services import depgraph, diagram, ingest, llm, pipeline
from app.services.agent import source_url
from app.services.impact import impact_stream
from app.services.index import drop_index

router = APIRouter(prefix="/api", tags=["projects"])
MAX_README_BYTES = 500_000


def _summary(p: Project) -> dict:
    return {"id": p.id, "name": p.name, "kind": p.kind, "status": p.status, "status_detail": p.status_detail,
            "source_url": p.source_url, "created_at": p.created_at, "expires_at": p.expires_at}


@router.get("/health")
def health():
    return {"llm": llm.health(), "db": db_status()}


@router.get("/projects")
def list_projects(db: Session = Depends(get_db), owner: str = Depends(owner_id)):
    rows = db.scalars(select(Project).where(Project.owner == owner).order_by(Project.created_at.desc())).all()
    return [_summary(p) for p in rows]


@router.post("/projects/git", status_code=201)
def create_git_project(body: GitProjectIn, bg: BackgroundTasks, db: Session = Depends(get_db),
                       owner: str = Depends(owner_id)):
    try:
        url, name = ingest.validate_repo_url(body.url)
    except ingest.IngestError as e:
        raise HTTPException(400, str(e))
    p = Project(owner=owner, kind="git", name=name, source_url=url.split("#")[0], status="queued",
                status_detail="Waiting to start...")
    db.add(p)
    db.commit()
    bg.add_task(pipeline.run_git_ingest, p.id, url)
    return _summary(p)


@router.post("/projects/readme", status_code=201)
async def create_readme_project(bg: BackgroundTasks, file: UploadFile | None = File(None),
                                text: str = Form(""), name: str = Form(""),
                                db: Session = Depends(get_db), owner: str = Depends(owner_id)):
    filename = "README.md"
    if file is not None and file.filename:
        raw = await file.read(MAX_README_BYTES + 1)
        if len(raw) > MAX_README_BYTES:
            raise HTTPException(413, "README is too large (max 500 KB).")
        text = raw.decode("utf-8", errors="replace")
        filename = file.filename.split("/")[-1].split("\\")[-1] or filename
    if not text.strip():
        raise HTTPException(400, "Upload a README.md file or paste its content.")
    if len(text) > MAX_README_BYTES:
        raise HTTPException(413, "README is too large (max 500 KB).")
    title = name.strip() or _title_from_readme(text) or filename
    p = Project(owner=owner, kind="readme", name=title[:200], status="queued", status_detail="Waiting to start...")
    db.add(p)
    db.commit()
    bg.add_task(pipeline.run_readme_ingest, p.id, filename, text)
    return _summary(p)


def _title_from_readme(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    return ""


@router.get("/projects/{project_id}")
def project_detail(p: Project = Depends(get_project)):
    return {**_summary(p), "branch": p.branch, "commit_sha": p.commit_sha, "stats": p.stats,
            "tech_stack": [{**t, "url": source_url(p, t["evidence"]["path"], t["evidence"]["line"])} for t in p.tech_stack or []],
            "overview": p.overview or {},
            "load_bearing": depgraph.load_bearing(p.dep_graph or {}) if p.kind == "git" else []}


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(p: Project = Depends(get_project), db: Session = Depends(get_db)):
    drop_index(p.id)
    db.delete(p)
    db.commit()


@router.get("/projects/{project_id}/files")
def list_files(p: Project = Depends(get_project), db: Session = Depends(get_db)):
    rows = db.execute(select(FileRow.path, FileRow.language, FileRow.lines).where(FileRow.project_id == p.id)
                      .order_by(FileRow.path)).all()
    return [{"path": r.path, "language": r.language, "lines": r.lines} for r in rows]


@router.get("/projects/{project_id}/file")
def get_file(path: str, start: int = 1, end: int = 0, p: Project = Depends(get_project), db: Session = Depends(get_db)):
    row = db.scalar(select(FileRow).where(FileRow.project_id == p.id, FileRow.path == path))
    if not row:
        raise HTTPException(404, "File not found.")
    lines = row.content.split("\n")
    end = end or len(lines)
    start = max(1, start)
    return {"path": row.path, "language": row.language, "start": start, "end": min(end, len(lines)),
            "total": len(lines), "text": "\n".join(lines[start - 1:end]), "url": source_url(p, row.path, start, end)}


def _require_ready(p: Project) -> None:
    if p.status != "ready":
        raise HTTPException(409, "The project is still being analyzed.")


@router.get("/projects/{project_id}/architecture")
def architecture(regenerate: bool = False, static: bool = False, p: Project = Depends(get_project)):
    _require_ready(p)
    if p.kind != "git":
        raise HTTPException(400, "Architecture diagrams are available for git repositories.")
    if p.diagram and not regenerate and not static:
        return p.diagram
    from app.services.index import get_index

    try:
        result = diagram.static_architecture(p, get_index(p.id)) if static else diagram.ai_architecture(p)
    except llm.LLMError as e:
        result = diagram.static_architecture(p, get_index(p.id))
        result["warning"] = f"AI diagram unavailable ({e}); showing the structure derived from the code instead."
    with session_scope() as db:
        row = db.get(Project, p.id)
        row.diagram = result
        row.touch()
    return result


@router.get("/projects/{project_id}/dependencies")
def dependencies(focus: str | None = None, tests: bool = False, all: bool = False, limit: int = 60, p: Project = Depends(get_project)):
    _require_ready(p)
    if p.kind != "git":
        raise HTTPException(400, "Dependency graphs are available for git repositories.")
    return diagram.dependency_diagram(p, focus=focus, include_tests=tests, all_links=all, limit=max(10, min(limit, 150)))


@router.post("/projects/{project_id}/impact")
def impact(body: ImpactIn, p: Project = Depends(get_project)):
    _require_ready(p)
    if p.kind != "git":
        raise HTTPException(400, "Impact analysis needs a git repository.")
    return StreamingResponse(sse(impact_stream(p, body.targets, body.description, body.level)),
                             media_type="text/event-stream")


@router.post("/projects/{project_id}/onboarding")
def onboarding(level: str = "balanced", regenerate: bool = False, p: Project = Depends(get_project)):
    _require_ready(p)
    if p.kind != "git":
        raise HTTPException(400, "The onboarding guide is available for git repositories.")
    level = level if level in ("simple", "balanced", "expert") else "balanced"
    cached = (p.onboarding or {}).get(level)

    def events():
        if cached and not regenerate:
            yield {"type": "reading_path", "items": cached["reading_path"]}
            yield {"type": "done", **{k: cached[k] for k in ("content", "citations", "warnings")}}
            return
        path = []
        for ev in pipeline.onboarding_stream(p, level):
            if ev["type"] == "reading_path":
                path = ev["items"]
            if ev["type"] == "done":
                with session_scope() as db:
                    row = db.get(Project, p.id)
                    row.onboarding = {**(row.onboarding or {}), level: {
                        "reading_path": path, "content": ev["content"], "citations": ev["citations"],
                        "warnings": ev["warnings"]}}
                    row.touch()
            yield ev

    return StreamingResponse(sse(events()), media_type="text/event-stream")
