"""Database engine and session helpers."""
import logging
import re
import threading
import time
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_settings

settings = get_settings()

if settings.database_url.startswith("sqlite"):
    _connect_args = {"check_same_thread": False}
elif "+psycopg" in settings.database_url:
    # Disable server-side prepared statements: required by PgBouncer-style poolers
    # (e.g. Supabase's transaction pooler on port 6543), harmless elsewhere.
    _connect_args = {"prepare_threshold": None, "connect_timeout": 5}  # fail fast instead of hanging
else:
    _connect_args = {}
engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5, max_overflow=5,
                       connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

if settings.database_url.startswith("sqlite"):  # dev/testing only: enforce ON DELETE CASCADE
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")


class Base(DeclarativeBase):
    pass


def init_db() -> None:
    from app import models  # noqa: F401  (register models)

    Base.metadata.create_all(engine)


# ---- availability: the app starts even when the database is down and reconnects on its own
log = logging.getLogger(__name__)
_state = {"ok": False, "error": "Database not checked yet", "checked": 0.0}
_lock = threading.Lock()


def describe_db_error(exc: Exception) -> str:
    """Turn a driver error into one plain sentence that says what to fix."""
    url = engine.url
    where = f"{url.host}:{url.port}" if url.host else str(url.database)
    msg = str(getattr(exc, "orig", None) or exc)
    low = msg.lower()
    if "password authentication failed" in low:
        return f"PostgreSQL rejected the password for user '{url.username}'. Check DATABASE_URL in .env."
    if m := re.search(r'database "([^"]+)" does not exist', msg):
        return f"The database '{m.group(1)}' does not exist on {where}. Create it (createdb {m.group(1)}) or fix DATABASE_URL."
    if "role" in low and "does not exist" in low:
        return f"The user '{url.username}' does not exist on {where}. Check DATABASE_URL in .env."
    if any(k in low for k in ("connection refused", "timeout expired", "timed out", "could not connect", "no route", "actively refused")):
        return f"Can't reach PostgreSQL at {where}. Is it running, and is the port in DATABASE_URL right?"
    if "could not translate host name" in low or "name or service not known" in low or "getaddrinfo" in low:
        return f"The database host '{url.host}' could not be found. Check DATABASE_URL in .env."
    return "Database error: " + msg.strip().splitlines()[0][:200]


def ensure_db(force: bool = False, retry_after: float = 10.0) -> str | None:
    """Return None when the database works, else a readable error. Re-checks at most every `retry_after` s."""
    if _state["ok"] and not force:
        return None
    with _lock:
        if not force and (_state["ok"] or time.monotonic() - _state["checked"] < retry_after):
            return None if _state["ok"] else _state["error"]
        try:
            init_db()
            if not _state["ok"]:
                log.info("Database connected (%s)", engine.url.render_as_string(hide_password=True))
            _state.update(ok=True, error=None)
        except Exception as e:  # noqa: BLE001
            _state.update(ok=False, error=describe_db_error(e))
            log.error("Database unavailable: %s", _state["error"])
        _state["checked"] = time.monotonic()
        return _state["error"]


def mark_db_down(exc: Exception) -> str:
    """Called when a request fails with a connection error, so the next requests re-check."""
    _state.update(ok=False, error=describe_db_error(exc), checked=0.0)
    return _state["error"]


def db_status() -> dict:
    return {"ok": _state["ok"], "error": _state["error"]}


def get_db():
    """FastAPI dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope():
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
