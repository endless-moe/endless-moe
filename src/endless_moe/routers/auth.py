from fastapi import Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.rate_limits import RateLimited
from endless_moe.data.users import PASSWORD_MIN_LENGTH
from endless_moe.deps import AppSettings, Auth, CurrentUser, load_user
from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH
from endless_moe.login_cookie import (
    clear_login_cookie,
    read_login_token,
    set_login_cookie,
)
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
from endless_moe.templating import templates

router = Router(tags=["auth"], include_in_schema=False, dependencies=[Depends(load_user)])

LOGIN_FAILED = "Incorrect username or password."


def _home() -> RedirectResponse:
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


def _register_page(
    request: Request,
    *,
    invite_code: str = "",
    username: str = "",
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        "_register_form.html" if is_htmx(request) else "register.html",
        {
            "invite_code": invite_code,
            "username": username,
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
        "_login_form.html" if is_htmx(request) else "login.html",
        {"username": username, "error": error},
        status_code=status_code,
    )


@router.get("/register")
async def register_form(request: Request, user: CurrentUser) -> Response:
    if user is not None:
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
) -> Response:
    try:
        await auth.register(
            invite_code=invite_code,
            username=username,
            password=password,
            password_confirm=password_confirm,
            origin=request_origin(request),
        )
    except RegistrationInvalid as error:
        return _register_page(
            request,
            invite_code=error.invite_code,
            username=error.username,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _register_page(
            request,
            invite_code=invite_code.strip(),
            username=username.strip(),
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, "/register/complete")


@router.get("/register/complete")
async def register_complete(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "register_complete.html")


@router.get("/login")
async def login_form(request: Request, user: CurrentUser) -> Response:
    if user is not None:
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
