"""Test setup: an isolated SQLite database and no network access to the LLM."""
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="repoguide-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["GROQ_API_KEY"] = "gsk_test_not_a_real_key"
os.environ["LLM_PROVIDER"] = "groq"

import pytest  # noqa: E402


@pytest.fixture
def fake_llm(monkeypatch):
    """Replace the model with a scripted reply and record the prompt it was given."""
    from app.services import llm

    calls = {"messages": None, "reply": "Not used."}

    def stream_chat(messages, temperature=0.1):
        calls["messages"] = messages
        yield from calls["reply"].split(" ")[:1] + [" " + w for w in calls["reply"].split(" ")[1:]]

    monkeypatch.setattr(llm, "stream_chat", stream_chat)
    return calls
