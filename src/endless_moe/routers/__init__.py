"""
HTTP handling: parse requests, call services, build responses.

Routes don't take database sessions or Valkey clients and never commit; services do, reached
through dependencies like `Auth`. The healthcheck is the exception: it probes the engine and
Valkey directly.
"""

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.posts import PostSort
from endless_moe.data.rate_limits import RateLimited
from endless_moe.lib.cursors import ItemKind, TimeCursor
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
    # post slugs
    "after": is_slug,
    "before": is_slug,
    # read by group pages only
    "all_subgroups": lambda value: value == "1",
}
_USER_PATH = re.compile(rf"/user/{USERNAME_PATTERN}")
# the user and bookmarks pages read their tab and the page cursors, time cursors
_TIME_LISTING_QUERY: dict[str, Callable[[str], bool]] = {
    "type": lambda value: value in ItemKind,
    "after": lambda value: TimeCursor.parse(value) is not None,
    "before": lambda value: TimeCursor.parse(value) is not None,
}


class OriginKind(StrEnum):
    """Which kind of allowlisted page a request came from; see `page_origin`."""

    POST_LISTING = "post_listing"
    POST = "post"
    REPORTS = "reports"
    MAIL = "mail"
    MOD_LOG = "mod_log"
    NOTIFICATIONS = "notifications"
    BOOKMARKS = "bookmarks"
    USER = "user"
    IGNORED = "ignored"
    GROUPS = "groups"


# pages whose post entries are listing items, swapped as one by an htmx action on them
LISTING_KINDS = frozenset(
    {OriginKind.POST_LISTING, OriginKind.BOOKMARKS, OriginKind.USER, OriginKind.IGNORED}
)
# pages listing comments as entries, each headed by its post, without replies
COMMENT_ENTRY_KINDS = frozenset({OriginKind.BOOKMARKS, OriginKind.USER})


@dataclass(frozen=True)
class PageOrigin:
    """A page an action came from: its re-encoded path and query, and its kind."""

    url: str
    kind: OriginKind


# a mod listing reads only its page cursors, slugs
_MOD_LISTING_QUERY: dict[str, Callable[[str], bool]] = {"after": is_slug, "before": is_slug}
# path, kind, and the query keys the page reads, each with whether a value is one it accepts.
# A "slug" group must be a slug; a "page" group is the URL returned in place of the whole path.
_ORIGIN_PAGES: list[tuple[re.Pattern[str], OriginKind, dict[str, Callable[[str], bool]]]] = [
    (_LISTING_PATH, OriginKind.POST_LISTING, _LISTING_QUERY),
    (_USER_PATH, OriginKind.USER, _TIME_LISTING_QUERY),
    # the title segment is optional and not checked: the post route redirects to its own
    (
        re.compile(rf"(?P<page>/~{GROUP_PATH_PATTERN}/(?P<slug>[^/]+))(/[^/]+)?"),
        OriginKind.POST,
        {},
    ),
    (re.compile("/mod/reports"), OriginKind.REPORTS, _MOD_LISTING_QUERY),
    (re.compile("/mod/mail/(?P<slug>[^/]+)"), OriginKind.MAIL, {}),
    (re.compile("/mod/log"), OriginKind.MOD_LOG, _MOD_LISTING_QUERY),
    # the page cursor is a notification slug
    (
        re.compile("/notifications"),
        OriginKind.NOTIFICATIONS,
        {"after": is_slug, "before": is_slug},
    ),
    (re.compile("/bookmarks"), OriginKind.BOOKMARKS, _TIME_LISTING_QUERY),
    # the ignored page reads only its page cursors
    (
        re.compile("/ignored"),
        OriginKind.IGNORED,
        {key: _TIME_LISTING_QUERY[key] for key in ("after", "before")},
    ),
    (re.compile("/groups"), OriginKind.GROUPS, {}),
]


def page_origin(request: Request, back: str = "") -> PageOrigin | None:
    """
    Return the allowlisted page `request` came from: `back` when non-empty, a path the server
    wrote into a form or link, else the `Referer` header, else for an htmx submission the
    `HX-Current-URL` header htmx sets from the page's address. `None` when that value is not on
    this site, not an allowlisted page, or has a query value the page wouldn't accept. Query
    keys the page doesn't read and the fragment are dropped.
    """
    if back:
        source = back
    elif (referer := request.headers.get("referer")) is not None:
        source = referer
    # a browser or extension can strip Referer; htmx sends the page's address itself
    elif is_htmx(request) and (current_url := request.headers.get("hx-current-url")) is not None:
        source = current_url
    else:
        return None
    if "\\" in source:
        return None
    try:
        parts = urlsplit(source)
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return None
    if back:
        if parts.scheme or parts.netloc:
            return None
    # netloc includes userinfo, so a Referer with userinfo never matches
    elif (parts.scheme, parts.netloc) != (request.url.scheme, request.url.netloc):
        return None
    found = next(
        (
            (match, kind, accepted)
            for path_pattern, kind, accepted in _ORIGIN_PAGES
            if (match := path_pattern.fullmatch(parts.path)) is not None
        ),
        None,
    )
    if found is None:
        return None
    match, kind, accepted = found
    groups = match.groupdict()
    if "slug" in groups and not is_slug(groups["slug"]):
        return None
    kept = [(key, value) for key, value in query if key in accepted]
    keys = [key for key, _ in kept]
    # a page reads one value per key, so a repeated key is ambiguous
    if len(set(keys)) != len(keys) or not all(accepted[key](value) for key, value in kept):
        return None
    path = groups.get("page") or parts.path
    return PageOrigin(f"{path}?{urlencode(kept)}" if kept else path, kind)
