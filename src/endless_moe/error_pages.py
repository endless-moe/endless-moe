"""HTML pages for HTTP errors on page routes."""

from http import HTTPStatus

from fastapi import Request, status
from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException
from starlette.responses import Response

from endless_moe.errors import Banned, NotAllowed, NotFound
from endless_moe.templating import templates

# routes read by machines keep FastAPI's JSON error bodies
_JSON_PREFIXES = ("/utility/",)


async def error_page(request: Request, exc: HTTPException) -> Response:
    """Render `error.html` with `exc`'s status and headers (e.g. `Allow` on a 405)."""
    if request.url.path.startswith(_JSON_PREFIXES):
        return await http_exception_handler(request, exc)
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": exc.status_code, "reason": HTTPStatus(exc.status_code).phrase},
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def not_found_page(request: Request, exc: NotFound) -> Response:
    return await error_page(request, HTTPException(status.HTTP_404_NOT_FOUND))


async def not_allowed_page(request: Request, exc: NotAllowed) -> Response:
    return await error_page(request, HTTPException(status.HTTP_403_FORBIDDEN))


async def banned_page(request: Request, exc: Banned) -> Response:
    """Render `banned.html` as a 403; `base.html` adds the ban notice."""
    return templates.TemplateResponse(
        request, "banned.html", {}, status_code=status.HTTP_403_FORBIDDEN
    )
