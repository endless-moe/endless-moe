from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import DbSession
from endless_moe.lib.hashing import hash_secret, normalize_secret
from endless_moe.models.user import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, validate_username
from endless_moe.services.users import (
    PASSWORD_MIN_LENGTH,
    UsernameTaken,
    create_user,
    username_is_taken,
    validate_password,
)
from endless_moe.templating import templates

router = APIRouter(tags=["auth"], include_in_schema=False)

# missing fields fall back to "" so they re-render the form instead of FastAPI's JSON 422
FormStr = Annotated[str, Form()]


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
async def register_form(request: Request) -> HTMLResponse:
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
