from fastapi import Depends, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import CurrentViewer, GrantServiceDep, current_viewer
from endless_moe.errors import NotAllowed
from endless_moe.routers import Router
from endless_moe.templating import mod_tabs, shows_mod_section, templates

router = Router(
    tags=["moderators"], include_in_schema=False, dependencies=[Depends(current_viewer)]
)


@router.get("/moderators")
async def moderators(
    request: Request, viewer: CurrentViewer, grant_service: GrantServiceDep
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    entries = await grant_service.roster(viewer)
    return templates.TemplateResponse(
        request,
        "moderators.html",
        {"entries": entries, "mod_tabs_shown": shows_mod_section(viewer)},
    )


@router.get("/mod")
async def mod(viewer: CurrentViewer) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    if not shows_mod_section(viewer):
        raise NotAllowed
    return RedirectResponse(mod_tabs(viewer)[0].href, status_code=status.HTTP_303_SEE_OTHER)
