"""Database engine and session helpers."""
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
    _connect_args = {"prepare_threshold": None}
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
