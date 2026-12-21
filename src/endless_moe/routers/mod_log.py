from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import CurrentViewer, ModLogServiceDep, current_viewer
from endless_moe.routers import FormStr, OriginKind, Router, page_origin, request_origin, see_other
from endless_moe.templating import templates

router = Router(tags=["mod_log"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/mod/log")
async def mod_log(
    request: Request,
    viewer: CurrentViewer,
    mod_log_service: ModLogServiceDep,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await mod_log_service.mod_log(viewer, after, before)
    return templates.TemplateResponse(
        request,
        "mod/log.html",
        {
            "entries": page.entries,
            "next_after": page.next_after,
            "prev_before": page.prev_before,
        },
    )


@router.post("/mod/post-log/{slug}/redact")
async def redact_post_log_entry(
    request: Request,
    viewer: CurrentViewer,
    mod_log_service: ModLogServiceDep,
    slug: str,
    reason: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    if not viewer.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    try:
        entry = await mod_log_service.redact(
            actor=viewer, slug=slug, reason=reason, origin=request_origin(request)
        )
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    # see page_origin; else back to the post
    page = page_origin(request)
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    return see_other(request, entry.post.url_path)
