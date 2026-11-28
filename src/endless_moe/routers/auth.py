from fastapi import BackgroundTasks, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.rate_limits import RateLimited
from endless_moe.data.users import PASSWORD_MIN_LENGTH
from endless_moe.deps import AppSettings, Auth, CurrentViewer, RecoveryServiceDep, current_viewer
from endless_moe.lib.emails import EMAIL_MAX_LENGTH
from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH
from endless_moe.login_cookie import (
    clear_login_cookie,
    read_login_token,
    set_login_cookie,
)
from endless_moe.models.user import EMAIL_NOTE_MAX_LENGTH
from endless_moe.routers import (
    FormStr,
    Router,
    is_htmx,
    rate_limited,
    request_origin,
    see_other,
    too_many_attempts,
)
from endless_moe.services.auth import RegistrationInvalid
from endless_moe.services.recovery import PasswordResetExpired, PasswordResetInvalid
from endless_moe.templating import templates

router = Router(tags=["auth"], include_in_schema=False, dependencies=[Depends(current_viewer)])

LOGIN_FAILED = "Incorrect username or password."


def _home() -> RedirectResponse:
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


def _register_page(
    request: Request,
    *,
    invite_code: str = "",
    username: str = "",
    email_note: str = "",
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        "auth/_register_form.html" if is_htmx(request) else "auth/register.html",
        {
            "invite_code": invite_code,
            "username": username,
            "email_note": email_note,
            "email_max_length": EMAIL_MAX_LENGTH,
            "email_note_max_length": EMAIL_NOTE_MAX_LENGTH,
            "errors": errors or {},
            "form_error": form_error,
            "username_min_length": USERNAME_MIN_LENGTH,
            "username_max_length": USERNAME_MAX_LENGTH,
            "password_min_length": PASSWORD_MIN_LENGTH,
        },
        status_code=status_code,
    )


def _login_page(
    request: Request,
    *,
    username: str = "",
    error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        "auth/_login_form.html" if is_htmx(request) else "auth/login.html",
        {"username": username, "error": error},
        status_code=status_code,
    )


@router.get("/register")
async def register_form(request: Request, viewer: CurrentViewer) -> Response:
    if viewer is not None:
        return _home()
    return _register_page(request)


@router.post("/register")
async def register(
    request: Request,
    auth: Auth,
    invite_code: FormStr = "",
    username: FormStr = "",
    password: FormStr = "",
    password_confirm: FormStr = "",
    email: FormStr = "",
    email_note: FormStr = "",
) -> Response:
    try:
        registration = await auth.register(
            invite_code=invite_code,
            username=username,
            password=password,
            password_confirm=password_confirm,
            email=email,
            email_note=email_note,
            origin=request_origin(request),
        )
    except RegistrationInvalid as error:
        return _register_page(
            request,
            invite_code=error.invite_code,
            username=error.username,
            email_note=error.email_note,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _register_page(
            request,
            invite_code=invite_code.strip(),
            username=username.strip(),
            email_note=email_note.strip(),
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    if registration.confirmation_sent is None:
        return see_other(request, "/register/complete")
    confirm = "sent" if registration.confirmation_sent else "failed"
    return see_other(request, f"/register/complete?confirm={confirm}")


@router.get("/register/complete")
async def register_complete(request: Request, confirm: str = "") -> HTMLResponse:
    return templates.TemplateResponse(request, "auth/register_complete.html", {"confirm": confirm})


@router.get("/login")
async def login_form(request: Request, viewer: CurrentViewer) -> Response:
    if viewer is not None:
        return _home()
    return _login_page(request)


@router.post("/login")
async def login(
    request: Request,
    auth: Auth,
    settings: AppSettings,
    username: FormStr = "",
    password: FormStr = "",
) -> Response:
    try:
        token = await auth.log_in(
            username=username,
            password=password,
            old_token=read_login_token(request, settings),
            origin=request_origin(request),
        )
    except RateLimited as error:
        page = _login_page(
            request,
            username=username.strip(),
            error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    if token is None:
        return _login_page(
            request,
            username=username.strip(),
            error=LOGIN_FAILED,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    response = see_other(request, "/")
    set_login_cookie(response, token, settings)
    return response


@router.post("/logout")
async def logout(request: Request, auth: Auth, settings: AppSettings) -> Response:
    await auth.log_out(read_login_token(request, settings), request_origin(request))
    response = _home()
    clear_login_cookie(response, settings)
    # logged-in pages are already no-store; this also drops any Chrome keeps in its
    # back/forward cache
    response.headers["clear-site-data"] = '"cache"'
    return response


def _reset_request_page(
    request: Request,
    *,
    username: str = "",
    form_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        (
            "auth/_password_reset_request_form.html"
            if is_htmx(request)
            else "auth/password_reset_request.html"
        ),
        {"username": username, "form_error": form_error, "email_max_length": EMAIL_MAX_LENGTH},
        status_code=status_code,
    )


def _reset_page(
    request: Request,
    token: str,
    *,
    errors: dict[str, str] | None = None,
    end_other_sessions: bool = True,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        "auth/_password_reset_form.html" if is_htmx(request) else "auth/password_reset.html",
        {
            "token": token,
            "errors": errors or {},
            "end_other_sessions": end_other_sessions,
            "password_min_length": PASSWORD_MIN_LENGTH,
        },
        status_code=status_code,
    )


def _reset_link_expired_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "link_expired.html",
        {"password_reset": True},
        status_code=status.HTTP_410_GONE,
    )


# logged-in users may reset too: these routes don't redirect them
@router.get("/password-reset")
async def password_reset_request_form(request: Request) -> HTMLResponse:
    return _reset_request_page(request)


@router.post("/password-reset")
async def request_password_reset(
    request: Request,
    background_tasks: BackgroundTasks,
    recovery_service: RecoveryServiceDep,
    username: FormStr = "",
    email: FormStr = "",
) -> Response:
    try:
        mail = await recovery_service.request_password_reset(
            username=username, email=email, origin=request_origin(request)
        )
    except RateLimited as error:
        page = _reset_request_page(
            request,
            username=username.strip(),
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    # sent after the response, so a match takes no longer to answer than a miss
    if mail is not None:
        background_tasks.add_task(recovery_service.send_reset_mail, mail)
    # one page for every outcome
    return see_other(request, "/password-reset/sent")


# before the token route, which would otherwise take "sent" as a token
@router.get("/password-reset/sent")
async def password_reset_sent(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "auth/password_reset_sent.html")


@router.get("/password-reset/{token}")
async def password_reset_form(
    request: Request, token: str, recovery_service: RecoveryServiceDep
) -> HTMLResponse:
    # GET changes nothing: mail scanners prefetch links
    if not await recovery_service.reset_token_live(token):
        return _reset_link_expired_page(request)
    return _reset_page(request, token)


@router.post("/password-reset/{token}")
async def reset_password(
    request: Request,
    token: str,
    recovery_service: RecoveryServiceDep,
    settings: AppSettings,
    password: FormStr = "",
    password_confirm: FormStr = "",
    end_other_sessions: FormStr = "",
) -> Response:
    try:
        login_token = await recovery_service.reset_password(
            token=token,
            password=password,
            password_confirm=password_confirm,
            end_other_sessions=end_other_sessions != "",
            old_login_token=read_login_token(request, settings),
            origin=request_origin(request),
        )
    except PasswordResetExpired:
        # htmx doesn't swap a 410; loading the link again shows the expired page, as the
        # token is gone
        if is_htmx(request):
            return see_other(request, request.url.path)
        return _reset_link_expired_page(request)
    except PasswordResetInvalid as error:
        return _reset_page(
            request,
            token,
            errors=error.errors,
            end_other_sessions=end_other_sessions != "",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    response = see_other(request, "/")
    set_login_cookie(response, login_token, settings)
    return response
