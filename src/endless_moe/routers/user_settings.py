from fastapi import Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import (
    AppSettings,
    Auth,
    CurrentUser,
    InviteServiceDep,
    UserServiceDep,
    load_user,
)
from endless_moe.lib.invite_codes import normalize_invite_code
from endless_moe.login_cookie import clear_login_cookie, read_login_token
from endless_moe.models.user import User
from endless_moe.routers import (
    FormStr,
    Router,
    is_htmx,
    rate_limited,
    request_origin,
    see_other,
    too_many_attempts,
)
from endless_moe.services.invites import InviteService, NoInvitesLeft
from endless_moe.services.users import UserDeletionInvalid
from endless_moe.templating import templates

router = Router(tags=["user settings"], include_in_schema=False, dependencies=[Depends(load_user)])

NO_INVITES_LEFT = "You have no invites remaining."


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _to_user_settings(section: str) -> RedirectResponse:
    return RedirectResponse(f"/settings#{section}", status_code=status.HTTP_303_SEE_OTHER)


async def _user_settings_page(
    request: Request,
    invite_service: InviteService,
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
            "overview": await invite_service.overview(user),
            "invite_expiry": invite_service.expiry,
            "invite_error": invite_error,
        },
        status_code=status_code,
    )


@router.get("/settings")
async def user_settings_page(
    request: Request, user: CurrentUser, invite_service: InviteServiceDep
) -> Response:
    if user is None:
        return _to_login()
    return await _user_settings_page(request, invite_service, user)


@router.post("/settings/invites")
async def generate_invite(
    request: Request, user: CurrentUser, invite_service: InviteServiceDep
) -> Response:
    if user is None:
        return see_other(request, "/login")
    try:
        await invite_service.generate(user, request_origin(request))
    except NoInvitesLeft:
        return await _user_settings_page(
            request,
            invite_service,
            user,
            invite_error=NO_INVITES_LEFT,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if is_htmx(request):
        return await _user_settings_page(request, invite_service, user)
    return _to_user_settings("invites")


@router.post("/settings/invites/revoke")
async def revoke_invite(
    request: Request, user: CurrentUser, invite_service: InviteServiceDep, code: FormStr = ""
) -> Response:
    if user is None:
        return see_other(request, "/login")
    # a malformed code can't match any stored one
    normalized = normalize_invite_code(code)
    if normalized is not None:
        await invite_service.revoke(user, normalized, request_origin(request))
    if is_htmx(request):
        return await _user_settings_page(request, invite_service, user)
    return _to_user_settings("invites")


def _delete_account_page(
    request: Request,
    *,
    values: dict[str, object] | None = None,
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "delete_account.html",
        {"values": values or {}, "errors": errors or {}, "form_error": form_error},
        status_code=status_code,
    )


@router.get("/settings/delete-account")
async def delete_account_form(request: Request, user: CurrentUser) -> Response:
    if user is None:
        return _to_login()
    return _delete_account_page(request)


@router.post("/settings/delete-account")
async def delete_account(
    request: Request,
    user: CurrentUser,
    user_service: UserServiceDep,
    auth: Auth,
    settings: AppSettings,
    password: FormStr = "",
    username: FormStr = "",
    content: FormStr = "",
) -> Response:
    if user is None:
        return _to_login()
    # radio buttons send nothing until one is chosen
    values: dict[str, object] = {"username": username.strip(), "content": content}
    try:
        await user_service.delete(
            user=user,
            password=password,
            username=username,
            delete_content={"delete": True, "keep": False}.get(content),
            origin=request_origin(request),
        )
    except UserDeletionInvalid as error:
        return _delete_account_page(
            request,
            values=values,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _delete_account_page(
            request,
            values=values,
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    # as the logout route does
    await auth.log_out(read_login_token(request, settings), request_origin(request))
    response = RedirectResponse("/account-deleted", status_code=status.HTTP_303_SEE_OTHER)
    clear_login_cookie(response, settings)
    response.headers["clear-site-data"] = '"cache"'
    return response


@router.get("/account-deleted")
async def account_deleted(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "account_deleted.html")
