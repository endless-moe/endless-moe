from fastapi import Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import BanServiceDep, CurrentViewer, current_viewer
from endless_moe.models.ban import BAN_MESSAGE_MAX_LENGTH
from endless_moe.routers import (
    FormStr,
    Router,
    listing_back,
    mod_back_url,
    request_origin,
    see_other,
)
from endless_moe.services.bans import BAN_DAYS_MAX, BanHistory, BanInvalid
from endless_moe.templating import templates

router = Router(tags=["mod_bans"], include_in_schema=False, dependencies=[Depends(current_viewer)])

# the duration select's fixed choices, in days
DURATION_PRESETS = ("1", "3", "7", "30")
DURATION_INVALID = f"Choose a duration, or enter a whole number of days from 1 to {BAN_DAYS_MAX}."


def _bans_page(
    request: Request,
    history: BanHistory,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "mod/bans.html",
        {
            "history": history,
            "values": values or {},
            "errors": errors or {},
            "duration_presets": DURATION_PRESETS,
            "ban_days_max": BAN_DAYS_MAX,
            "ban_message_max_length": BAN_MESSAGE_MAX_LENGTH,
        },
        status_code=status_code,
    )


@router.get("/mod/bans/{username}")
async def bans(
    request: Request,
    viewer: CurrentViewer,
    ban_service: BanServiceDep,
    username: str,
    # the slugs of the post or comment the "Ban" link was on
    post: str = "",
    comment: str = "",
    # the listing the link was on; see listing_back
    back: str = "",
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    history = await ban_service.history(viewer, username)
    if history.user.username != username:
        return RedirectResponse(
            f"/mod/bans/{history.user.username}", status_code=status.HTTP_301_MOVED_PERMANENTLY
        )
    return _bans_page(
        request,
        history,
        values={
            "post": post.lower(),
            "comment": comment.lower(),
            "back": listing_back(back) or "",
        },
    )


@router.post("/mod/bans/{username}")
async def ban(
    request: Request,
    viewer: CurrentViewer,
    ban_service: BanServiceDep,
    username: str,
    duration: FormStr = "",
    custom_days: FormStr = "",
    reason: FormStr = "",
    message: FormStr = "",
    post: FormStr = "",
    comment: FormStr = "",
    # the listing the Ban link was on; see mod_back_url
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # slugs are lowercase; the re-rendered form keeps them
    values = {
        "duration": duration,
        "custom_days": custom_days,
        "reason": reason,
        "message": message,
        "post": post.lower(),
        "comment": comment.lower(),
        "back": listing_back(back) or "",
    }
    days: int | None = None
    if duration != "permanent":
        try:
            # int() strips whitespace; ValueError past 4300 digits as well as for non-integers
            days = int(custom_days if duration == "custom" else duration)
        except ValueError:
            days = 0
        # the presets are the only other values the form offers
        if (duration != "custom" and duration not in DURATION_PRESETS) or not (
            1 <= days <= BAN_DAYS_MAX
        ):
            history = await ban_service.history(viewer, username)
            return _bans_page(
                request,
                history,
                values=values,
                errors={"duration": DURATION_INVALID},
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
    try:
        await ban_service.ban(
            actor=viewer,
            username=username,
            days=days,
            reason=reason,
            message=message,
            post_slug=values["post"] or None,
            comment_slug=values["comment"] or None,
            origin=request_origin(request),
        )
    except BanInvalid as error:
        return _bans_page(
            request,
            await ban_service.history(viewer, username),
            values=values,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return see_other(request, values["back"] or f"/mod/bans/{username}")


@router.post("/mod/bans/{username}/unban")
async def unban(
    request: Request,
    viewer: CurrentViewer,
    ban_service: BanServiceDep,
    username: str,
    reason: FormStr = "",
    # the reference block on a team conversation sends mail-<slug>; see mod_back_url
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        await ban_service.unban(
            actor=viewer, username=username, reason=reason, origin=request_origin(request)
        )
    except ValueError as error:
        return _bans_page(
            request,
            await ban_service.history(viewer, username),
            values={"unban_reason": reason},
            errors={"unban_reason": str(error)},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return see_other(request, mod_back_url(back) or f"/mod/bans/{username}")
