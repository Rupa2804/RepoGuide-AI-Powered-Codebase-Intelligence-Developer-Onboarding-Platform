"""Citation and path verification stays strict."""
from app.services import agent
from app.services.agent import Source
from tests.helpers import make_index

AUTH = "\n".join(f"# line {i}" for i in range(1, 121)) + "\ndef require_user(request):\n    return request.cookies.get('session')\n"
IDX = make_index({"app/auth.py": AUTH, "app/models/user.py": "class User:\n    id: int\n", "README.md": "# Demo\n\nA demo app.\n",
                  "app/routers/v1/items.py": "def items():\n    return []\n"})
SRCS = [Source(1, "app/auth.py", 115, 122, "Python", "def require_user(request): return request.cookies.get('session')"),
        Source(2, "app/models/user.py", 1, 2, "Python", "class User: id: int"),
        Source(3, "README.md", 1, 3, "Markdown", "# Demo A demo app.")]


def v(text):
    return agent.verify(text, SRCS, IDX)


def test_invented_citation_is_removed_and_reported():
    clean, cits, warns = v("Users are checked by require_user before routes run [7].")
    assert "[7]" not in clean
    assert any("never provided" in w for w in warns)


def test_valid_citation_kept():
    clean, cits, warns = v("Sessions come from a cookie in `require_user` [1].")
    assert "[1]" in clean and [c["n"] for c in cits] == [1]
    assert not warns


def test_line_refs():
    assert not v("The check lives in `app/auth.py:121` [1].")[2]
    assert any("not among the sources" in w for w in v("The check is at `app/auth.py:40` [1].")[2])
    assert any("don't exist" in w for w in v("The check is at `app/auth.py:900` [1].")[2])


def test_invented_path_is_flagged():
    _, _, warns = v("Routes live in `app/handlers/` [1].")
    assert any("app/handlers" in w for w in warns)


def test_nested_folder_is_not_flagged():
    # app/routers/ exists only through app/routers/v1/items.py: it must not be called invented
    _, _, warns = v("Versioned routes live under `app/routers/` and `app/routers/v1/` [1].")
    assert not any("app/routers" in w for w in warns), warns


def test_method_call_is_not_a_path():
    _, _, warns = v("It reads the cookie with `request.cookies.get()` [1].")
    assert not warns


def test_documented_section_must_cite_docs():
    text = "**In short:** A demo app [3].\n\n**Documented:** It is a demo app [3]. It manages users [2].\n\n**Inferred from code:** Users log in [1]."
    _, _, warns = v(text)
    assert any("Documented" in w and "app/models/user.py" in w for w in warns)
    ok = "**Documented:** It is a demo app [3].\n\n**Inferred from code:** The models suggest user accounts [2]."
    assert not v(ok)[2]


def test_native_citation_format_normalised():
    clean, cits, _ = v("Cookie based sessions【1†L115-L122】.")
    assert "[1]" in clean and cits


def test_glob_matching_real_files_is_accepted():
    assert not v("Models are in `app/models/*.py` [2].")[2]
    assert any("app/schemas/*.py" in w for w in v("Schemas are in `app/schemas/*.py` [2].")[2])
