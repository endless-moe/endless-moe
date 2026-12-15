"""
The page width cookie's name and attributes, and the page width a request renders with.

Setting and clearing share the attributes: browsers ignore a clear whose name or path differs.
"""

from typing import Literal

from fastapi import Request, Response

from endless_moe.config import Settings
from endless_moe.models.user_preferences import PageWidth
from endless_moe.models.viewer import Viewer

PAGE_WIDTH_COOKIE = "page_width"
PAGE_WIDTH_COOKIE_MAX_AGE = 365 * 24 * 3600
SAME_SITE: Literal["lax"] = "lax"


def device_page_width(request: Request) -> PageWidth | None:
    """Return this device's page width cookie as a `PageWidth`, or `None` if absent or invalid."""
    try:
        return PageWidth(request.cookies.get(PAGE_WIDTH_COOKIE, ""))
    except ValueError:
        return None


def resolve_page_width(request: Request) -> PageWidth:
    """Return the device's page width, else the logged-in viewer's account width, else narrow."""
    page_width = device_page_width(request)
    if page_width is not None:
        return page_width
    # set by the current_viewer dependency; absent on routes without it
    viewer: Viewer | None = getattr(request.state, "viewer", None)
    if viewer is not None:
        return viewer.preferences.page_width
    return PageWidth.NARROW


def set_page_width_cookie(response: Response, page_width: PageWidth, settings: Settings) -> None:
    response.set_cookie(
        PAGE_WIDTH_COOKIE,
        page_width.value,
        max_age=PAGE_WIDTH_COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=not settings.is_local,
        samesite=SAME_SITE,
    )


def clear_page_width_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        PAGE_WIDTH_COOKIE,
        path="/",
        httponly=True,
        secure=not settings.is_local,
        samesite=SAME_SITE,
    )
