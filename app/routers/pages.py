"""HTML pages."""
import json

from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, get_settings
from app.services.llm import active_model

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
STATIC = BASE_DIR / "app" / "static"


def asset(path: str) -> str:
    """URL of a static file with a version taken from its modification time, so updates are never served stale."""
    try:
        v = int((STATIC / path).stat().st_mtime)
    except OSError:
        v = 0
    return f"/static/{path}?v={v}"


def import_map() -> str:
    """Versioned URLs for the app's own JS modules, including the ones they import from each other."""
    mods = sorted(p.name for p in (STATIC / "js").glob("*.js"))
    return json.dumps({"imports": {f"/static/js/{m}": asset(f"js/{m}") for m in mods}})


templates.env.globals.update(asset=asset, import_map=import_map)


@router.get("/")
def landing(request: Request):
    return templates.TemplateResponse(request, "landing.html", {"retention_days": get_settings().retention_days})


@router.get("/app")
def app_page(request: Request):
    s = get_settings()
    return templates.TemplateResponse(request, "app.html", {"retention_days": s.retention_days, "model": active_model()})
