"""Shared request dependencies: anonymous browser identity and ownership checks."""
import json
import secrets
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Chat, Project

COOKIE = "rg_uid"


def owner_id(request: Request) -> str:
    """Anonymous per-browser id set by middleware in main.py."""
    return request.state.owner


def new_owner_id() -> str:
    return secrets.token_hex(16)


def get_project(project_id: str, db: Session = Depends(get_db), owner: str = Depends(owner_id)) -> Project:
    p = db.get(Project, project_id)
    if not p or p.owner != owner:
        raise HTTPException(404, "Project not found (it may have expired).")
    return p


def get_chat(chat_id: str, db: Session = Depends(get_db), owner: str = Depends(owner_id)) -> Chat:
    c = db.get(Chat, chat_id)
    if not c or c.project.owner != owner:
        raise HTTPException(404, "Chat not found (it may have expired).")
    return c


def sse(events: Iterator[dict]) -> Iterator[str]:
    """Serialize events as Server-Sent Events, converting errors into an event."""
    from app.services.llm import LLMError

    try:
        for ev in events:
            yield "data: " + json.dumps(ev, default=str) + "\n\n"
    except LLMError as e:
        yield "data: " + json.dumps({"type": "error", "message": str(e)}) + "\n\n"
    except Exception as e:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).exception("stream failed")
        yield "data: " + json.dumps({"type": "error", "message": f"Something went wrong: {e}"}) + "\n\n"
