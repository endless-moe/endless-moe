"""
HTTP handling: parse requests, call services, build responses.

Routes don't take database sessions or Valkey clients and never commit; services do, reached
through dependencies like `Auth`. The healthcheck is the exception: it probes the engine and
Valkey directly.
"""

import math
import re
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.posts import PostSort
from endless_moe.data.rate_limits import RateLimited
from endless_moe.lib.group_paths import GROUP_PATH_PATTERN
from endless_moe.lib.slug import is_slug
from endless_moe.lib.usernames import USERNAME_PATTERN
from endless_moe.models.audit_event import Origin
from endless_moe.services.posts import ListingPeriod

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


_LISTING_PATH = re.compile(rf"/(~{GROUP_PATH_PATTERN})?")
# the query keys the front and group pages read, each with whether a value is one they accept
_LISTING_QUERY: dict[str, Callable[[str], bool]] = {
    "sort": lambda value: value in PostSort,
    "period": lambda value: value in ListingPeriod,
    # a post slug
    "after": is_slug,
}
LISTING_QUERY_KEYS = set(_LISTING_QUERY)
_USER_PATH = re.compile(rf"/user/{USERNAME_PATTERN}")
# the user page reads only the page cursor
_USER_QUERY: dict[str, Callable[[str], bool]] = {"after": is_slug}


def listing_back(back: str) -> str | None:
    """
    Return `back` re-encoded if it's a listing's path and query, with only query keys that
    page reads, each with a value it accepts: the front page `/` or a group page `/~<group
    path>` with "sort", "period" and "after", or a user page `/user/<username>` with "after";
    else `None`.
    """
    if "\\" in back:
        return None
    try:
        parts = urlsplit(back)
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
    except ValueError:
        return None
    if parts.scheme or parts.netloc or parts.fragment:
        return None
    if _LISTING_PATH.fullmatch(parts.path):
        accepted = _LISTING_QUERY
    elif _USER_PATH.fullmatch(parts.path):
        accepted = _USER_QUERY
    else:
        return None
    if not all(key in accepted and accepted[key](value) for key, value in query):
        return None
    return f"{parts.path}?{urlencode(query)}" if query else parts.path


def mod_back_url(back: str) -> str | None:
    """
    Return where a form's `back` field sends the viewer after the action: "reports" is the
    report queue, "mail-<slug>" that team conversation, a listing's path and query that listing
    (see `listing_back`); `None` for anything else.
    """
    if back == "reports":
        return "/mod/reports"
    if back.startswith("mail-"):
        slug = back.removeprefix("mail-").lower()
        if is_slug(slug):
            return f"/mod/mail/{slug}"
    return listing_back(back)
