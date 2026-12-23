"""Retention: delete projects (and their files, chats, messages) after expiry."""
import asyncio
import logging
import shutil
import time

from sqlalchemy import select

from app.config import get_settings
from app.db import session_scope
from app.models import Project, utcnow
from app.services.index import drop_index

log = logging.getLogger(__name__)


def purge_expired() -> int:
    with session_scope() as db:
        expired = db.scalars(select(Project).where(Project.expires_at < utcnow())).all()
        for p in expired:
            drop_index(p.id)
            db.delete(p)
        n = len(expired)
    # leftover clone dirs from crashed jobs (older than 1 hour)
    data_dir = get_settings().data_dir
    if data_dir.exists():
        for d in data_dir.glob("clone-*"):
            if d.is_dir() and time.time() - d.stat().st_mtime > 3600:
                shutil.rmtree(d, ignore_errors=True)
    if n:
        log.info("purged %d expired projects", n)
    return n


async def cleanup_loop(interval_seconds: int = 3600) -> None:
    while True:
        try:
            from app.db import ensure_db

            if await asyncio.to_thread(ensure_db) is None:  # skip quietly while the database is down
                await asyncio.to_thread(purge_expired)
        except Exception:  # noqa: BLE001
            log.exception("cleanup failed")
        await asyncio.sleep(interval_seconds)
