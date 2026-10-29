from fastapi import Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import CurrentUser, Inviting, load_user
from endless_moe.lib.invite_codes import normalize_invite_code
from endless_moe.models.user import User
from endless_moe.routers import FormStr, Router, is_htmx, see_other
from endless_moe.services.inviting import InvitingService, NoInvitesLeft
from endless_moe.templating import templates

router = Router(tags=["user settings"], include_in_schema=False, dependencies=[Depends(load_user)])

NO_INVITES_LEFT = "You have no invites remaining."


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _to_user_settings(section: str) -> RedirectResponse:
    return RedirectResponse(f"/settings#{section}", status_code=status.HTTP_303_SEE_OTHER)


async def _user_settings_page(
    request: Request,
    inviting: InvitingService,
    user: User,
    *,
    invite_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    """
    Render the whole page, loading every section's data; each section has its own error.

    htmx requests get the invites section alone, to swap in place.
    """
    return templates.TemplateResponse(
        request,
        "_invites_section.html" if is_htmx(request) else "user_settings.html",
        {
            "overview": await inviting.overview(user),
            "invite_expiry": inviting.expiry,
            "invite_error": invite_error,
        },
        status_code=status_code,
    )


@router.get("/settings")
async def user_settings_page(request: Request, user: CurrentUser, inviting: Inviting) -> Response:
    if user is None:
        return _to_login()
    return await _user_settings_page(request, inviting, user)


@router.post("/settings/invites")
async def generate_invite(request: Request, user: CurrentUser, inviting: Inviting) -> Response:
    if user is None:
        return see_other(request, "/login")
    try:
        await inviting.generate(user)
    except NoInvitesLeft:
        return await _user_settings_page(
            request,
            inviting,
            user,
            invite_error=NO_INVITES_LEFT,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if is_htmx(request):
        return await _user_settings_page(request, inviting, user)
    return _to_user_settings("invites")


@router.post("/settings/invites/revoke")
async def revoke_invite(
    request: Request, user: CurrentUser, inviting: Inviting, code: FormStr = ""
) -> Response:
    if user is None:
        return see_other(request, "/login")
    # a malformed code can't match any stored one
    normalized = normalize_invite_code(code)
    if normalized is not None:
        await inviting.revoke(user, normalized)
    if is_htmx(request):
        return await _user_settings_page(request, inviting, user)
    return _to_user_settings("invites")
