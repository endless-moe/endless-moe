from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from endless_moe.deps import load_user
from endless_moe.templating import templates

router = APIRouter(tags=["pages"], include_in_schema=False, dependencies=[Depends(load_user)])


@router.get("/")
async def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "home.html")
