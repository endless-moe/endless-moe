from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from endless_moe.templating import templates

router = APIRouter(tags=["pages"], include_in_schema=False)


@router.get("/")
async def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "home.html")
