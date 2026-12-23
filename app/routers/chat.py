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
    msgs = list(c.messages)
    if body.replace_from is not None:
        target = next((m for m in msgs if m.id == body.replace_from), None)
        if target is None or target.role != "user":
            raise HTTPException(404, "That message is not part of this chat, or it is not one of your messages.")
        cut = msgs.index(target)
        for m in msgs[cut:]:
            db.delete(m)
        msgs = msgs[:cut]
        if cut == 0:
            c.title = "New chat"
    history = [{"role": m.role, "content": m.content} for m in msgs]
    user_msg = Message(chat_id=c.id, role="user", content=body.content)
    db.add(user_msg)
    db.flush()
    user_msg_id = user_msg.id
    if c.title == "New chat":
        c.title = body.content.strip().split("\n")[0][:80]
    c.updated_at = utcnow()
    project.touch()
    db.commit()
    db.expunge(project)
    chat_id = c.id

    def save(final: dict) -> int:
        content = final["content"]
        if final["warnings"]:
            content += "\n\n" + "\n".join(f"> ⚠ {w}" for w in final["warnings"])
        with session_scope() as s:
            m = Message(chat_id=chat_id, role="assistant", content=content, citations=final["citations"])
            s.add(m)
            ch = s.get(Chat, chat_id)
            if ch:
                ch.updated_at = utcnow()
            s.flush()
            return m.id

    def events():
        saved = False
        partial: list[str] = []
        try:
            for ev in agent.answer(project, body.content, history, body.level):
                if ev["type"] == "done":
                    # store before telling the client, so it can edit or copy by id right away
                    ev = {**ev, "message_id": save(ev), "user_message_id": user_msg_id}
                    saved = True
                elif ev["type"] == "token":
                    partial.append(ev["text"])
                yield ev
        except Exception as e:
            # keep what was already written, clearly marked as interrupted and unverified
            if partial and not saved:
                save({"content": "".join(partial), "citations": [],
                      "warnings": [f"This answer was interrupted ({e}). It was not checked against the codebase."]})
            raise

    return StreamingResponse(sse(events()), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
