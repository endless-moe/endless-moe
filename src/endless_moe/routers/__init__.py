"""
HTTP handling: parse requests, call services, build responses.

Routes don't take database sessions or Valkey clients and never commit; services do, reached
through dependencies like `Auth`. The healthcheck is the exception: it probes the engine and
Valkey directly.
"""

import math
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.rate_limits import RateLimited
from endless_moe.lib.slug import is_slug
from endless_moe.models.audit_event import Origin

# missing fields fall back to "" so they re-render the form instead of FastAPI's JSON 422
FormStr = Annotated[str, Form()]


class Router(APIRouter):
    """
    `APIRouter` that also answers HEAD on every GET route.

    Starlette routes accept HEAD wherever they accept GET, but FastAPI's don't, so HEAD gets a
    405. Each GET route gets a HEAD twin with the same endpoint, left out of the OpenAPI schema;
    listing HEAD on the route itself would put a duplicate operation in the schema. Starlette
    drops the body of a response to HEAD, so the handler runs as it does for GET.
    """

    def add_api_route(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        super().add_api_route(path, endpoint, **kwargs)
        # FastAPI's default when no methods are given
        if "GET" in (kwargs.get("methods") or ["GET"]):
            super().add_api_route(
                path, endpoint, **{**kwargs, "methods": ["HEAD"], "include_in_schema": False}
            )


def request_origin(request: Request) -> Origin:
    # no client over a unix socket; those requests all share one rate limit
    ip = request.client.host if request.client is not None else None
    return Origin(ip=ip, user_agent=request.headers.get("user-agent"))


def too_many_attempts(error: RateLimited) -> str:
    minutes = math.ceil(error.retry_after.total_seconds() / 60)
    return f"Too many attempts. Try again in {minutes} minute{'' if minutes == 1 else 's'}."


def rate_limited(response: HTMLResponse, error: RateLimited) -> HTMLResponse:
    response.headers["retry-after"] = str(math.ceil(error.retry_after.total_seconds()))
    return response


def is_htmx(request: Request) -> bool:
    """
    Return whether `request` is an htmx form submission.

    Only POST responses change shape for htmx here; a GET carrying the header gets the full
    page. The Source GETs in `routers/posts.py` are the exception: they check the header
    themselves and send `Vary: HX-Request`.
    """
    return request.method == "POST" and request.headers.get("hx-request") == "true"


def see_other(request: Request, url: str) -> Response:
    # htmx follows a 303 itself and would swap the target page into the form
    if is_htmx(request):
        return Response(status_code=204, headers={"hx-redirect": url})
    return RedirectResponse(url, status_code=303)


def mod_back_url(back: str) -> str | None:
    """
    Return where a moderation form's `back` field sends the holder after the action: "reports"
    is the report queue, "mail-<slug>" that team conversation; `None` for anything else.
    """
    if back == "reports":
        return "/mod/reports"
    if back.startswith("mail-"):
        slug = back.removeprefix("mail-").lower()
        if is_slug(slug):
            return f"/mod/mail/{slug}"
    return None
