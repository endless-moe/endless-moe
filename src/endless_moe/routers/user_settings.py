from typing import Literal

from fastapi import Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.connectors.mail import MailFailed
from endless_moe.data.rate_limits import RateLimited
from endless_moe.data.users import PASSWORD_MIN_LENGTH
from endless_moe.deps import (
    AppSettings,
    Auth,
    CurrentViewer,
    InviteServiceDep,
    RecoveryServiceDep,
    UserServiceDep,
    current_viewer,
)
from endless_moe.lib.emails import EMAIL_MAX_LENGTH
from endless_moe.lib.invite_codes import normalize_invite_code
from endless_moe.login_cookie import clear_login_cookie, read_login_token, set_login_cookie
from endless_moe.models.user import EMAIL_NOTE_MAX_LENGTH
from endless_moe.models.viewer import Viewer
from endless_moe.routers import (
    FormStr,
    Router,
    is_htmx,
    rate_limited,
    request_origin,
    see_other,
    too_many_attempts,
)
from endless_moe.services.auth import PasswordChangeInvalid
from endless_moe.services.invites import InviteService, NoInvitesLeft
from endless_moe.services.recovery import EmailChangeInvalid, RecoveryService
from endless_moe.services.users import UserDeletionInvalid
from endless_moe.templating import templates

router = Router(
    tags=["user settings"], include_in_schema=False, dependencies=[Depends(current_viewer)]
)

NO_INVITES_LEFT = "You have no invites remaining."
EMAIL_CONFIRM_SENT = "Check your inbox for a confirm link. It expires in 24 hours."
EMAIL_REMOVED = "Recovery email removed."
EMAIL_SEND_FAILED = "Couldn't send the confirm email. Try again later."
PASSWORD_CHANGED = "Password changed."
PASSWORD_CHANGED_OTHERS_ENDED = "Password changed. Other sessions are logged out."


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _to_section(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


type SettingsPage = Literal["display", "account", "invites"]

_PAGE_SECTIONS: dict[SettingsPage, tuple[str, ...]] = {
    "display": ("display",),
    "account": ("password", "recovery"),
    "invites": ("invites",),
}


async def _settings_page(
    request: Request,
    invite_service: InviteService,
    recovery_service: RecoveryService,
    viewer: Viewer,
    *,
    page: SettingsPage,
    section: str,
    context: dict[str, object] | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    """
    Render `page` whole, loading the data of each of its sections; each section has its own
    messages, passed in `context`.

    htmx requests get `section` alone, to swap in place, loading only its data. Other requests
    ignore `section`: the GET routes pass the page's first section, and every section renders.
    """
    sections = (section,) if is_htmx(request) else _PAGE_SECTIONS[page]
    data: dict[str, object] = {}
    if "invites" in sections:
        data["overview"] = await invite_service.overview(viewer)
        data["invite_expiry"] = invite_service.expiry
    if "password" in sections:
        data["password_min_length"] = PASSWORD_MIN_LENGTH
    if "recovery" in sections:
        data["email_status"] = await recovery_service.email_status(viewer)
        data["email_max_length"] = EMAIL_MAX_LENGTH
        data["email_note_max_length"] = EMAIL_NOTE_MAX_LENGTH
    return templates.TemplateResponse(
        request,
        f"settings/_{section}_section.html" if is_htmx(request) else f"settings/{page}.html",
        data | (context or {}),
        status_code=status_code,
    )


@router.get("/settings/display")
async def display_settings_page(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
) -> Response:
    if viewer is None:
        return _to_login()
    return await _settings_page(
        request, invite_service, recovery_service, viewer, page="display", section="display"
    )


@router.get("/settings/account")
async def account_settings_page(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
) -> Response:
    if viewer is None:
        return _to_login()
    return await _settings_page(
        request, invite_service, recovery_service, viewer, page="account", section="password"
    )


@router.get("/invites")
async def invites_page(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
) -> Response:
    if viewer is None:
        return _to_login()
    return await _settings_page(
        request, invite_service, recovery_service, viewer, page="invites", section="invites"
    )


@router.post("/invites")
async def generate_invite(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        await invite_service.generate(viewer, request_origin(request))
    except NoInvitesLeft:
        return await _settings_page(
            request,
            invite_service,
            recovery_service,
            viewer,
            page="invites",
            section="invites",
            context={"invite_error": NO_INVITES_LEFT},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if is_htmx(request):
        return await _settings_page(
            request, invite_service, recovery_service, viewer, page="invites", section="invites"
        )
    return _to_section("/invites")


@router.post("/invites/revoke")
async def revoke_invite(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
    code: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # a malformed code can't match any stored one
    normalized = normalize_invite_code(code)
    if normalized is not None:
        await invite_service.revoke(viewer, normalized, request_origin(request))
    if is_htmx(request):
        return await _settings_page(
            request, invite_service, recovery_service, viewer, page="invites", section="invites"
        )
    return _to_section("/invites")


@router.post("/settings/email")
async def set_email(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
    email: FormStr = "",
    email_note: FormStr = "",
    password: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the typed email is never echoed back; htmx-forms.js restores it after an error swap
    context: dict[str, object] = {"email_note_value": email_note.strip()}
    status_code = status.HTTP_200_OK
    try:
        await recovery_service.request_email_change(
            actor=viewer, email=email, note=email_note, password=password
        )
    except EmailChangeInvalid as error:
        context["email_errors"] = error.errors
        status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    except RateLimited as error:
        context["email_form_error"] = too_many_attempts(error)
        page = await _settings_page(
            request,
            invite_service,
            recovery_service,
            viewer,
            page="account",
            section="recovery",
            context=context,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    except MailFailed:
        context["email_form_error"] = EMAIL_SEND_FAILED
        status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    else:
        if not is_htmx(request):
            return _to_section("/settings/account#recovery")
        context = {"recovery_message": EMAIL_CONFIRM_SENT}
    return await _settings_page(
        request,
        invite_service,
        recovery_service,
        viewer,
        page="account",
        section="recovery",
        context=context,
        status_code=status_code,
    )


@router.post("/settings/email/remove")
async def remove_email(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
    password: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    context: dict[str, object] = {}
    status_code = status.HTTP_200_OK
    try:
        await recovery_service.remove_email(
            actor=viewer, password=password, origin=request_origin(request)
        )
    except EmailChangeInvalid as error:
        context["remove_errors"] = error.errors
        status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    except RateLimited as error:
        context["remove_form_error"] = too_many_attempts(error)
        page = await _settings_page(
            request,
            invite_service,
            recovery_service,
            viewer,
            page="account",
            section="recovery",
            context=context,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    else:
        if not is_htmx(request):
            return _to_section("/settings/account#recovery")
        context["recovery_message"] = EMAIL_REMOVED
    return await _settings_page(
        request,
        invite_service,
        recovery_service,
        viewer,
        page="account",
        section="recovery",
        context=context,
        status_code=status_code,
    )


@router.post("/settings/password")
async def change_password(
    request: Request,
    viewer: CurrentViewer,
    auth: Auth,
    settings: AppSettings,
    invite_service: InviteServiceDep,
    recovery_service: RecoveryServiceDep,
    current_password: FormStr = "",
    password: FormStr = "",
    password_confirm: FormStr = "",
    end_other_sessions: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    ending_others = end_other_sessions != ""
    # the typed passwords are never echoed back; htmx-forms.js restores them after an error swap
    context: dict[str, object] = {"end_other_sessions_checked": ending_others}
    try:
        token = await auth.change_password(
            actor=viewer,
            current_password=current_password,
            password=password,
            password_confirm=password_confirm,
            end_other_sessions=ending_others,
            old_token=read_login_token(request, settings),
            origin=request_origin(request),
        )
    except PasswordChangeInvalid as error:
        context["password_errors"] = error.errors
        return await _settings_page(
            request,
            invite_service,
            recovery_service,
            viewer,
            page="account",
            section="password",
            context=context,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        context["password_form_error"] = too_many_attempts(error)
        page = await _settings_page(
            request,
            invite_service,
            recovery_service,
            viewer,
            page="account",
            section="password",
            context=context,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    response: Response
    if is_htmx(request):
        message = PASSWORD_CHANGED_OTHERS_ENDED if ending_others else PASSWORD_CHANGED
        response = await _settings_page(
            request,
            invite_service,
            recovery_service,
            viewer,
            page="account",
            section="password",
            context={"password_message": message},
        )
    else:
        response = _to_section("/settings/account#password")
    set_login_cookie(response, token, settings)
    return response


def _link_expired_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "link_expired.html", status_code=status.HTTP_410_GONE
    )


# no login required: the token is enough
@router.get("/settings/email/confirm/{token}")
async def email_confirm_form(
    request: Request, token: str, recovery_service: RecoveryServiceDep
) -> HTMLResponse:
    # GET changes nothing: mail scanners prefetch links
    if not await recovery_service.email_confirmation_live(token):
        return _link_expired_page(request)
    return templates.TemplateResponse(request, "settings/email_confirm.html")


@router.post("/settings/email/confirm/{token}")
async def confirm_email(
    request: Request, token: str, recovery_service: RecoveryServiceDep
) -> Response:
    if not await recovery_service.confirm_email(token=token, origin=request_origin(request)):
        return _link_expired_page(request)
    return _to_section("/settings/account#recovery")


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
        "settings/delete_account.html",
        {"values": values or {}, "errors": errors or {}, "form_error": form_error},
        status_code=status_code,
    )


@router.get("/settings/delete-account")
async def delete_account_form(request: Request, viewer: CurrentViewer) -> Response:
    if viewer is None:
        return _to_login()
    return _delete_account_page(request)


@router.post("/settings/delete-account")
async def delete_account(
    request: Request,
    viewer: CurrentViewer,
    user_service: UserServiceDep,
    auth: Auth,
    settings: AppSettings,
    password: FormStr = "",
    username: FormStr = "",
    content: FormStr = "",
    messages: FormStr = "",
) -> Response:
    if viewer is None:
        return _to_login()
    # radio buttons send nothing until one is chosen
    values: dict[str, object] = {
        "username": username.strip(),
        "content": content,
        "messages": messages,
    }
    try:
        await user_service.delete(
            actor=viewer,
            password=password,
            username=username,
            delete_content={"delete": True, "keep": False}.get(content),
            delete_messages={"delete": True, "keep": False}.get(messages),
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
    return templates.TemplateResponse(request, "settings/account_deleted.html")
