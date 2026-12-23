"""Chat endpoints (ChatGPT-style threads per project) with streamed answers."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db, session_scope
from app.deps import get_chat, get_project, sse
from app.models import Chat, Message, Project, utcnow
from app.schemas import MessageIn
from app.services import agent

router = APIRouter(prefix="/api", tags=["chat"])


def _chat_summary(c: Chat) -> dict:
    return {"id": c.id, "project_id": c.project_id, "title": c.title, "updated_at": c.updated_at}


@router.get("/projects/{project_id}/chats")
def list_chats(p: Project = Depends(get_project), db: Session = Depends(get_db)):
    rows = db.scalars(select(Chat).where(Chat.project_id == p.id).order_by(Chat.updated_at.desc())).all()
    return [_chat_summary(c) for c in rows]


@router.post("/projects/{project_id}/chats", status_code=201)
def create_chat(p: Project = Depends(get_project), db: Session = Depends(get_db)):
    c = Chat(project_id=p.id)
    db.add(c)
    p.touch()
    db.commit()
    return _chat_summary(c)


@router.get("/chats/{chat_id}")
def get_chat_messages(c: Chat = Depends(get_chat)):
    return {**_chat_summary(c), "messages": [
        {"id": m.id, "role": m.role, "content": m.content, "citations": m.citations, "created_at": m.created_at}
        for m in c.messages]}


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(c: Chat = Depends(get_chat), db: Session = Depends(get_db)):
    db.delete(c)
    db.commit()


@router.post("/chats/{chat_id}/messages")
def send_message(body: MessageIn, c: Chat = Depends(get_chat), db: Session = Depends(get_db)):
    project = c.project
    if project.status != "ready":
        raise HTTPException(409, "The project is still being analyzed. Please wait until it is ready.")
    history = [{"role": m.role, "content": m.content} for m in c.messages]
    db.add(Message(chat_id=c.id, role="user", content=body.content))
    if c.title == "New chat":
        c.title = body.content.strip().split("\n")[0][:80]
    c.updated_at = utcnow()
    project.touch()
    db.commit()
    db.expunge(project)
    chat_id = c.id

    def events():
        final = None
        extra = {}
        try:
            for ev in agent.answer(project, body.content, history, body.level):
                if ev["type"] == "done":
                    final = ev
                elif ev["type"] == "impact":
                    extra["impact"] = ev["report"]
                yield ev
        finally:
            if final:
                content = final["content"]
                if final["warnings"]:
                    content += "\n\n" + "\n".join(f"> ⚠ {w}" for w in final["warnings"])
                with session_scope() as s:
                    s.add(Message(chat_id=chat_id, role="assistant", content=content, citations=final["citations"]))
                    ch = s.get(Chat, chat_id)
                    if ch:
                        ch.updated_at = utcnow()

    return StreamingResponse(sse(events()), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
