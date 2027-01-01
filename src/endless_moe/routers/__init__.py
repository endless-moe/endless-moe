"""
HTTP handling. Routes parse requests, call services and build responses.

Routes leave database sessions and Valkey clients to the services. The healthcheck is the exception
because it probes both directly.
"""

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.rate_limits import RateLimited
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.lib.group_paths import GROUP_PATH_PATTERN
from endless_moe.lib.slug import is_slug
from endless_moe.lib.usernames import USERNAME_PATTERN
from endless_moe.models.audit_event import Origin
from endless_moe.models.listing import FilterKind, ListingFilter, ListingPeriod, PostSort
from endless_moe.models.post import validate_domain
from endless_moe.services.tags import parse_tag

# missing fields fall back to "" so they re-render the form instead of FastAPI's JSON 422
FormStr = Annotated[str, Form()]


class Router(APIRouter):
    """
    `APIRouter` that also answers HEAD on every GET route.

    FastAPI answers HEAD with a 405 by default. HEAD gets a separate route because adding it to the
    GET route would put a duplicate operation in the OpenAPI schema. Starlette drops the body.
    """

    def add_api_route(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        super().add_api_route(path, endpoint, **kwargs)
        # FastAPI's default when no methods are given
        if "GET" in (kwargs.get("methods") or ["GET"]):
            super().add_api_route(
                path, endpoint, **{**kwargs, "methods": ["HEAD"], "include_in_schema": False}
            )


def request_origin(request: Request) -> Origin:
    # no client over a unix socket. those requests all share one rate limit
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
    Check if `request` is an htmx form submission.

    GET requests don't count and get the full page. The few GET routes with a fragment for htmx
    check the header themselves and send `Vary: HX-Request`.
    """
    return request.method == "POST" and request.headers.get("hx-request") == "true"


def see_other(request: Request, url: str) -> Response:
    # htmx follows a 303 itself and would swap the target page into the form
    if is_htmx(request):
        return Response(status_code=204, headers={"hx-redirect": url})
    return RedirectResponse(url, status_code=303)


def parse_filter(tag: str | None, domain: str | None) -> ListingFilter | None:
    """
    Get the tag or domain from a request's `tag` and `domain` values. None if it has neither.

    Both together or an invalid value end the request with a 404.
    """
    if tag is not None and domain is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        if tag is not None:
            return ListingFilter(FilterKind.TAG, parse_tag(tag))
        if domain is not None:
            return ListingFilter(FilterKind.DOMAIN, validate_domain(domain))
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return None


def _accepted_by(parse: Callable[[str], object]) -> Callable[[str], bool]:
    """Turn a function that raises `ValueError` for a bad value into a check."""

    def check(value: str) -> bool:
        try:
            parse(value)
        except ValueError:
            return False
        return True

    return check


_LISTING_PATH = re.compile(rf"/(~{GROUP_PATH_PATTERN})?")
# query keys that the home and group pages read, with a check for each value
_LISTING_QUERY: dict[str, Callable[[str], bool]] = {
    "sort": lambda value: value in PostSort,
    "period": lambda value: value in ListingPeriod,
    # post slugs
    "after": is_slug,
    "before": is_slug,
    # read by group pages only
    "all_subgroups": lambda value: value == "1",
    "unfiltered": lambda value: value == "1",
    "tag": _accepted_by(parse_tag),
    "domain": _accepted_by(validate_domain),
    # read by the home page only
    "all_groups": lambda value: value == "1",
}
_USER_PATH = re.compile(rf"/user/{USERNAME_PATTERN}")
# query keys that the user, bookmarks and votes pages read
_TIME_LISTING_QUERY: dict[str, Callable[[str], bool]] = {
    "type": lambda value: value in ItemKind,
    "after": lambda value: TimeCursor.parse(value) is not None,
    "before": lambda value: TimeCursor.parse(value) is not None,
}


class OriginKind(StrEnum):
    """Kinds of pages that actions can return to."""

    POST_LISTING = "post_listing"
    POST = "post"
    REPORTS = "reports"
    MAIL = "mail"
    MOD_LOG = "mod_log"
    NOTIFICATIONS = "notifications"
    BOOKMARKS = "bookmarks"
    VOTES = "votes"
    USER = "user"
    IGNORED = "ignored"
    IGNORED_TAGS = "ignored_tags"
    GROUPS = "groups"


# on these pages an htmx action on a post swaps its whole listing item
LISTING_KINDS = frozenset(
    {
        OriginKind.POST_LISTING,
        OriginKind.BOOKMARKS,
        OriginKind.VOTES,
        OriginKind.USER,
        OriginKind.IGNORED,
    }
)
# these pages list comments on their own without their replies
COMMENT_ENTRY_KINDS = frozenset({OriginKind.BOOKMARKS, OriginKind.VOTES, OriginKind.USER})


@dataclass(frozen=True)
class PageOrigin:
    """A page that an action can return to. `url` is only the path and query."""

    url: str
    kind: OriginKind


_MOD_LISTING_QUERY: dict[str, Callable[[str], bool]] = {"after": is_slug, "before": is_slug}
# path, kind and the query keys the page reads with a check for each value. a "slug" group has to be
# a slug. a "page" group is used as the URL instead of the whole path
_ORIGIN_PAGES: list[tuple[re.Pattern[str], OriginKind, dict[str, Callable[[str], bool]]]] = [
    (_LISTING_PATH, OriginKind.POST_LISTING, _LISTING_QUERY),
    (_USER_PATH, OriginKind.USER, _TIME_LISTING_QUERY),
    # the title is dropped because the post route redirects to the current one
    (
        re.compile(rf"(?P<page>/~{GROUP_PATH_PATTERN}/(?P<slug>[^/]+))(/[^/]+)?"),
        OriginKind.POST,
        {},
    ),
    (re.compile("/mod/reports"), OriginKind.REPORTS, _MOD_LISTING_QUERY),
    (re.compile("/mod/mail/(?P<slug>[^/]+)"), OriginKind.MAIL, {}),
    (re.compile("/mod/log"), OriginKind.MOD_LOG, _MOD_LISTING_QUERY),
    (
        re.compile("/notifications"),
        OriginKind.NOTIFICATIONS,
        {"after": is_slug, "before": is_slug},
    ),
    (re.compile("/bookmarks"), OriginKind.BOOKMARKS, _TIME_LISTING_QUERY),
    (re.compile("/votes"), OriginKind.VOTES, _TIME_LISTING_QUERY),
    (
        re.compile("/ignored"),
        OriginKind.IGNORED,
        {key: _TIME_LISTING_QUERY[key] for key in ("after", "before")},
    ),
    # an error without htmx renders the page at the form's path
    (re.compile("(?P<page>/ignored/tags)(/add)?"), OriginKind.IGNORED_TAGS, {}),
    (re.compile("/groups"), OriginKind.GROUPS, {}),
]


def page_origin(request: Request, back: str = "") -> PageOrigin | None:
    """
    Get the page `request` came from if it's in `_ORIGIN_PAGES`. The result is safe to redirect to.

    `back` is a path from a form field and wins over the `Referer` header. `HX-Current-URL` is only
    used for htmx submissions without a `Referer`. Returns None if the page is on another site or
    has a query value it doesn't accept. Query keys the page doesn't read are dropped.
    """
    if back:
        source = back
    elif (referer := request.headers.get("referer")) is not None:
        source = referer
    # browsers and extensions can strip Referer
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
