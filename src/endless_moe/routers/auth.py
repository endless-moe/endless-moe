from typing import Annotated

from fastapi import Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import AppSettings, Auth, CurrentUser, load_user
from endless_moe.login_cookie import (
    clear_login_cookie,
    read_login_token,
    set_login_cookie,
)
from endless_moe.models.user import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH
from endless_moe.routers import Router
from endless_moe.services.auth import RegistrationInvalid
from endless_moe.services.users import PASSWORD_MIN_LENGTH
from endless_moe.templating import templates

router = Router(tags=["auth"], include_in_schema=False, dependencies=[Depends(load_user)])

# missing fields fall back to "" so they re-render the form instead of FastAPI's JSON 422
FormStr = Annotated[str, Form()]

LOGIN_FAILED = "Incorrect username or password."


def _home() -> RedirectResponse:
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


def _register_page(
    request: Request,
    *,
    username: str = "",
    errors: dict[str, str] | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "register.html",
        {
            "username": username,
            "errors": errors or {},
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
    return templates.TemplateResponse(
        request, "login.html", {"username": username, "error": error}, status_code=status_code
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
    username: FormStr = "",
    password: FormStr = "",
    password_confirm: FormStr = "",
) -> Response:
    try:
        await auth.register(username=username, password=password, password_confirm=password_confirm)
    except RegistrationInvalid as error:
        return _register_page(
            request,
            username=error.username,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return RedirectResponse("/register/complete", status_code=status.HTTP_303_SEE_OTHER)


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
    token = await auth.log_in(
        username=username, password=password, old_token=read_login_token(request, settings)
    )
    if token is None:
        return _login_page(
            request,
            username=username.strip(),
            error=LOGIN_FAILED,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    response = _home()
    set_login_cookie(response, token, settings)
    return response


@router.post("/logout")
async def logout(request: Request, auth: Auth, settings: AppSettings) -> Response:
    await auth.log_out(read_login_token(request, settings))
    response = _home()
    clear_login_cookie(response, settings)
    # logged-in pages are already no-store; this also drops any Chrome keeps in its
    # back/forward cache
    response.headers["clear-site-data"] = '"cache"'
    return response
