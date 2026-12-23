"""Edit and resend: replace_from replaces that message and everything after it; ids come back on done."""
import json

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal, init_db
from app.models import Chat, Message, Project
from app.services import agent


@pytest.fixture
def client(monkeypatch):
    init_db()

    def fake_answer(project, question, history, level="balanced"):
        fake_answer.seen.append((question, [h["content"] for h in history]))
        yield {"type": "sources", "sources": []}
        yield {"type": "token", "text": "Answer to " + question}
        yield {"type": "done", "content": "Answer to " + question, "citations": [], "warnings": []}
    fake_answer.seen = []
    monkeypatch.setattr(agent, "answer", fake_answer)
    c = TestClient(__import__("app.main", fromlist=["app"]).app)
    c.get("/api/projects")  # sets the anonymous cookie (avoids /api/health, which calls the LLM)
    c.fake = fake_answer
    return c


def _project(client):
    uid = client.cookies.get("rg_uid")
    with SessionLocal() as db:
        p = Project(owner=uid, kind="readme", name="demo", status="ready")
        db.add(p)
        db.commit()
        return p.id


def _send(client, chat_id, content, replace_from=None):
    body = {"content": content}
    if replace_from is not None:
        body["replace_from"] = replace_from
    r = client.post(f"/api/chats/{chat_id}/messages", json=body)
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    return r, events


def test_edit_replaces_message_and_following(client):
    pid = _project(client)
    chat = client.post(f"/api/projects/{pid}/chats").json()
    _, ev1 = _send(client, chat["id"], "first question")
    done1 = ev1[-1]
    assert done1["type"] == "done" and done1["user_message_id"] and done1["message_id"]
    _send(client, chat["id"], "second question")
    _send(client, chat["id"], "third question")

    msgs = client.get(f"/api/chats/{chat['id']}").json()["messages"]
    second_id = [m for m in msgs if m["content"] == "second question"][0]["id"]
    _, ev = _send(client, chat["id"], "second, edited", replace_from=second_id)
    assert ev[-1]["type"] == "done"
    assert client.fake.seen[-1] == ("second, edited", ["first question", "Answer to first question"])

    msgs = client.get(f"/api/chats/{chat['id']}").json()["messages"]
    assert [m["content"] for m in msgs] == ["first question", "Answer to first question", "second, edited", "Answer to second, edited"]


def test_editing_first_message_renames_chat(client):
    pid = _project(client)
    chat = client.post(f"/api/projects/{pid}/chats").json()
    _, ev = _send(client, chat["id"], "old title question")
    _send(client, chat["id"], "renamed question", replace_from=ev[-1]["user_message_id"])
    data = client.get(f"/api/chats/{chat['id']}").json()
    assert data["title"] == "renamed question"
    assert [m["content"] for m in data["messages"]] == ["renamed question", "Answer to renamed question"]


def test_cannot_replace_assistant_or_foreign_message(client):
    pid = _project(client)
    chat = client.post(f"/api/projects/{pid}/chats").json()
    _, ev = _send(client, chat["id"], "question")
    r, _ = _send(client, chat["id"], "x", replace_from=ev[-1]["message_id"])
    assert r.status_code == 404
    r, _ = _send(client, chat["id"], "x", replace_from=999999)
    assert r.status_code == 404


def test_send_without_replace_from_unchanged(client):
    pid = _project(client)
    chat = client.post(f"/api/projects/{pid}/chats").json()
    r, ev = _send(client, chat["id"], "plain question")
    assert r.status_code == 200 and [e["type"] for e in ev] == ["sources", "token", "done"]


def test_static_files_revalidate(client):
    r = client.get("/static/js/app.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_app_page_versions_its_scripts(client):
    html = client.get("/app").text
    assert '<script type="importmap">' in html and "/static/js/render.js?v=" in html
    assert 'src="/static/js/app.js?v=' in html and "/static/css/style.css?v=" in html
