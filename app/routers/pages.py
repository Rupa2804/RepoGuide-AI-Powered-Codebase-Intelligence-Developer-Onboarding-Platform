"""HTML pages."""
from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR, get_settings
from app.services.llm import active_model

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")


@router.get("/")
def landing(request: Request):
    return templates.TemplateResponse(request, "landing.html", {"retention_days": get_settings().retention_days})


@router.get("/app")
def app_page(request: Request):
    s = get_settings()
    return templates.TemplateResponse(request, "app.html", {"retention_days": s.retention_days, "model": active_model()})
