"""RepoGuide FastAPI application."""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from app.config import BASE_DIR, get_settings
from app.db import init_db
from app.deps import COOKIE, new_owner_id
from app.routers import chat, pages, projects
from app.services.cleanup import cleanup_loop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_settings().data_dir.mkdir(parents=True, exist_ok=True)
    init_db()
    task = asyncio.create_task(cleanup_loop())
    yield
    task.cancel()


app = FastAPI(title="RepoGuide", lifespan=lifespan)


@app.middleware("http")
async def anonymous_identity(request: Request, call_next):
    """Each browser gets an anonymous id so it only sees its own projects and chats."""
    uid = request.cookies.get(COOKIE)
    fresh = not uid or len(uid) != 32
    request.state.owner = new_owner_id() if fresh else uid
    response = await call_next(request)
    if fresh:
        response.set_cookie(COOKIE, request.state.owner, max_age=60 * 60 * 24 * 365, httponly=True, samesite="lax")
    return response


app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
app.include_router(pages.router)
app.include_router(projects.router)
app.include_router(chat.router)
