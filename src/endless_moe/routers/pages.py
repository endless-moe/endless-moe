from fastapi import Depends, Request
from fastapi.responses import HTMLResponse

from endless_moe.deps import load_user
from endless_moe.routers import Router
from endless_moe.templating import templates

router = Router(tags=["pages"], include_in_schema=False, dependencies=[Depends(load_user)])


@router.get("/")
async def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "home.html")
