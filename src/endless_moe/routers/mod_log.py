from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import CurrentViewer, ModLogServiceDep, load_user
from endless_moe.routers import FormStr, Router, request_origin, see_other
from endless_moe.templating import templates

router = Router(tags=["mod_log"], include_in_schema=False, dependencies=[Depends(load_user)])


@router.get("/mod/log")
async def mod_log(
    request: Request,
    user: CurrentViewer,
    mod_log_service: ModLogServiceDep,
    after: str | None = None,
) -> Response:
    if user is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    page = await mod_log_service.mod_log(user, after)
    return templates.TemplateResponse(
        request,
        "mod/log.html",
        {"entries": page.entries, "next_after": page.next_after},
    )


@router.post("/mod/post-log/{slug}/redact")
async def redact_post_log_entry(
    request: Request,
    user: CurrentViewer,
    mod_log_service: ModLogServiceDep,
    slug: str,
    reason: FormStr = "",
    # "modlog" when the form was on the moderation log; else back to the post
    back: FormStr = "",
) -> Response:
    if user is None:
        return see_other(request, "/login")
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    try:
        entry = await mod_log_service.redact(
            actor=user, slug=slug, reason=reason, origin=request_origin(request)
        )
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    return see_other(request, "/mod/log" if back == "modlog" else entry.post.url_path)
