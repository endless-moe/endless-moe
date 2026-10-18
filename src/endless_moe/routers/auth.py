from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import AppSettings, CurrentUser, DbSession, RedisClient, load_user
from endless_moe.lib.hashing import hash_secret, normalize_secret
from endless_moe.models.user import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, validate_username
from endless_moe.services.sessions import create_session, delete_session
from endless_moe.services.users import (
    PASSWORD_MIN_LENGTH,
    UsernameTaken,
    authenticate,
    create_user,
    username_is_taken,
    validate_password,
)
from endless_moe.session_cookie import (
    clear_session_cookie,
    read_session_token,
    set_session_cookie,
)
from endless_moe.templating import templates

router = APIRouter(tags=["auth"], include_in_schema=False, dependencies=[Depends(load_user)])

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


def _validate(username: str, password: str, password_confirm: str) -> dict[str, str]:
    errors = {}
    try:
        validate_username(username)
    except ValueError as error:
        errors["username"] = str(error)
    try:
        validate_password(password)
    except ValueError as error:
        errors["password"] = str(error)
    if password != password_confirm:
        errors["password_confirm"] = "Passwords don't match."
    return errors


@router.get("/register")
async def register_form(request: Request, user: CurrentUser) -> Response:
    if user is not None:
        return _home()
    return _register_page(request)


@router.post("/register")
async def register(
    request: Request,
    session: DbSession,
    username: FormStr = "",
    password: FormStr = "",
    password_confirm: FormStr = "",
) -> Response:
    # strip the username only; passwords are normalized, never stripped
    username = username.strip()
    password = normalize_secret(password)
    password_confirm = normalize_secret(password_confirm)

    errors = _validate(username, password, password_confirm)
    # taken name will return before trying to hash password
    if not errors and await username_is_taken(session, username):
        errors["username"] = str(UsernameTaken(username))
    if not errors:
        try:
            await create_user(session, username=username, password_hash=await hash_secret(password))
        except UsernameTaken as error:
            errors["username"] = str(error)

    if errors:
        return _register_page(
            request,
            username=username,
            errors=errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    await session.commit()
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
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    username: FormStr = "",
    password: FormStr = "",
) -> Response:
    # same handling as registration, so the password verifies as it was hashed
    username = username.strip()
    user = await authenticate(session, username=username, password=password)
    if user is None:
        return _login_page(
            request,
            username=username,
            error=LOGIN_FAILED,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    # persists a rehash from authenticate
    await session.commit()

    # a fresh token on every login, so a token planted before login never becomes valid
    old_token = read_session_token(request, settings)
    if old_token is not None:
        await delete_session(redis, old_token)
    response = _home()
    set_session_cookie(response, await create_session(redis, user.id), settings)
    return response


@router.post("/logout")
async def logout(request: Request, redis: RedisClient, settings: AppSettings) -> Response:
    token = read_session_token(request, settings)
    if token is not None:
        await delete_session(redis, token)
    response = _home()
    clear_session_cookie(response, settings)
    # logged-in pages are already no-store; this also drops any Chrome keeps in its
    # back/forward cache
    response.headers["clear-site-data"] = '"cache"'
    return response
