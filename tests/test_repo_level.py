"""Repository-level questions ("Who is it for?") must draw on README, entry points, routes and models."""
import pytest

from app.services import repomap
from app.services.index import tokenize
from tests import fixtures
from tests.helpers import make_project, run_answer


def paths(sources):
    return [s["path"] for s in sources]


# ---------------------------------------------------------------- routing

@pytest.mark.parametrize("q", [
    "Who is it for?", "who are target audiance", "where do we use this project. who are target audiance",
    "What does this project do?", "What is the purpose of this repo?", "Give me an overview",
    "What are the main features?", "What problem does it solve?", "Who uses this?", "What are the use cases?",
    "What is the tech stack?", "How does the app work?",
])
def test_repo_level_questions_are_detected(q):
    assert repomap.is_repo_level(q)


@pytest.mark.parametrize("q", [
    "How is an SLA breach calculated?", "What does verify() do in agent.py?", "Where is the database session created?",
    "Explain the Payment model", "Why does login fail with a 401?",
])
def test_specific_questions_are_not_repo_level(q):
    assert not repomap.is_repo_level(q)


def test_audience_question_has_few_search_words():
    # the root cause: after stopwords, only "target" survives, and it matches sla_policy's response_target
    assert tokenize("Who is it for?") == []
    assert set(tokenize("where do we use this project. who are target audiance")) <= {"target", "audiance", "audience"}


# ---------------------------------------------------------------- Smart-prop (real layout)

@pytest.mark.parametrize("q", ["Who is it for?", "where do we use this project. who are target audiance"])
def test_smart_prop_audience_uses_readme_entry_point_and_models(monkeypatch, fake_llm, q):
    project, idx = make_project(fixtures.smart_prop(), "smartprop")
    sources, _ = run_answer(monkeypatch, project, idx, q)
    got = paths(sources)
    assert got[0] == "README.md"
    assert "app/main.py" in got
    models = [p for p in got if p.startswith("app/models/")]
    assert len(models) >= 4, got
    # people/role models come before sla_policy for an audience question
    for people in ("app/models/tenant.py", "app/models/user.py", "app/models/technician.py", "app/models/role.py"):
        assert people in got
    assert got != ["app/models/sla_policy.py"]
    assert len(got) <= 14


def test_smart_prop_prompt_has_repo_map_and_section_rules(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.smart_prop(), "smartprop")
    run_answer(monkeypatch, project, idx, "Who is it for?")
    context = fake_llm["messages"][-1]["content"] if "SOURCES" in fake_llm["messages"][-1]["content"] else \
        "\n".join(m["content"] for m in fake_llm["messages"])
    assert "REPOSITORY MAP" in context
    assert "GET /health (app/main.py:" in context
    assert "HTTP endpoints found (1)" in context
    assert "Tenant (app/models/tenant.py)" in context
    assert "app/routers" not in context  # nothing that does not exist
    assert "**Documented:**" in context and "**Could not determine:**" in context


def test_history_does_not_hijack_repo_level_question(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.smart_prop(), "smartprop")
    history = [{"role": "user", "content": "How is the SLA response_target and resolution_target used?"},
               {"role": "assistant", "content": "It is stored on SLAPolicy [1]."}]
    sources, _ = run_answer(monkeypatch, project, idx, "Who is it for?", history)
    got = paths(sources)
    assert got[0] == "README.md"
    assert "app/main.py" in got


def test_follow_up_still_uses_history(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.smart_prop(), "smartprop")
    history = [{"role": "user", "content": "Explain the maintenance ticket priority"},
               {"role": "assistant", "content": "See MaintenanceTicket [1]."}]
    sources, _ = run_answer(monkeypatch, project, idx, "and why?", history)
    assert paths(sources)[0] == "app/models/maintenance_ticket.py"


def test_specific_question_still_ranks_the_specific_file(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.smart_prop(), "smartprop")
    sources, _ = run_answer(monkeypatch, project, idx, "How is an SLA response target and resolution target defined?")
    assert paths(sources)[0] == "app/models/sla_policy.py"


def test_without_readme_still_finds_evidence(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.smart_prop(readme=False), "smartprop")
    sources, _ = run_answer(monkeypatch, project, idx, "Who is it for?")
    got = paths(sources)
    assert "README.md" not in got
    assert "app/main.py" in got and "requirements.txt" in got
    assert sum(p.startswith("app/models/") for p in got) >= 4
    ctx = "\n".join(m["content"] for m in fake_llm["messages"])
    assert "Documentation files: none found (no README)" in ctx


def test_with_routers_includes_route_files(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.smart_prop(routers=True), "smartprop")
    sources, _ = run_answer(monkeypatch, project, idx, "What does this project do?")
    got = paths(sources)
    assert "app/routers/properties.py" in got and "app/routers/tickets.py" in got
    ctx = "\n".join(m["content"] for m in fake_llm["messages"])
    assert "POST / (app/routers/tickets.py:" in ctx


def test_evidence_respects_budget():
    project, idx = make_project(fixtures.smart_prop(routers=True), "smartprop")
    chunks = repomap.repo_level_chunks(idx, project.stats["entry_points"], "Who is it for?", budget=3000)
    assert sum(len(c.text) + 80 for c in chunks) <= 3000 + 600  # the first README chunk is always kept
    assert len({c.path for c in chunks}) >= 3


# ---------------------------------------------------------------- other repository types

def test_express_repo(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.EXPRESS_APP, "shopfront")
    sources, _ = run_answer(monkeypatch, project, idx, "What does this project do?")
    got = paths(sources)
    assert {"package.json", "server.js", "routes/orders.js"} <= set(got)
    assert "models/order.js" in got or "models/customer.js" in got
    ctx = "\n".join(m["content"] for m in fake_llm["messages"])
    assert "GET / (routes/orders.js:" in ctx
    assert "Order (models/order.js)" in ctx


def test_django_repo(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.DJANGO_APP, "clinic")
    sources, _ = run_answer(monkeypatch, project, idx, "Who is it for?")
    got = paths(sources)
    assert "clinic/urls.py" in got and "appointments/models.py" in got
    ctx = "\n".join(m["content"] for m in fake_llm["messages"])
    assert "Patient (appointments/models.py)" in ctx and "appointments/" in ctx


def test_library_without_routes(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.LIBRARY, "tinyretry")
    sources, _ = run_answer(monkeypatch, project, idx, "What is the purpose of this repo?")
    got = paths(sources)
    assert got[0] == "README.md" and "pyproject.toml" in got
    ctx = "\n".join(m["content"] for m in fake_llm["messages"])
    assert "HTTP endpoints found: none" in ctx and "Data models found: none" in ctx


def test_readme_only_project(monkeypatch, fake_llm):
    project, idx = make_project(fixtures.README_ONLY, "hikebook", kind="readme")
    sources, _ = run_answer(monkeypatch, project, idx, "Who is it for?")
    assert paths(sources) == ["README.md"]
    ctx = "\n".join(m["content"] for m in fake_llm["messages"])
    assert "REPOSITORY MAP (verified" not in ctx
    assert "Club organisers" in ctx
