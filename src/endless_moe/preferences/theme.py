"""
The theme cookie's name and attributes, and the theme a request renders with.

Setting and clearing share the attributes: browsers ignore a clear whose name or path differs.
"""

from typing import Literal

from fastapi import Request, Response

from endless_moe.config import Settings
from endless_moe.models.user_preferences import Theme
from endless_moe.models.viewer import Viewer

THEME_COOKIE = "theme"
THEME_COOKIE_MAX_AGE = 365 * 24 * 3600
SAME_SITE: Literal["lax"] = "lax"

# the same colors as --background-secondary in main.css; change together
THEME_COLORS: dict[Theme, str] = {
    Theme.LIGHT: "#eee",
    Theme.DARK: "#24272c",
    Theme.SOLARIZED_LIGHT: "#eee8d5",
    Theme.SOLARIZED_DARK: "#073642",
    Theme.GRUVBOX_LIGHT: "#ebdbb2",
    Theme.GRUVBOX_DARK: "#3c3836",
    Theme.ALUCARD: "#ece9df",
    Theme.DRACULA: "#343746",
}

# the color-scheme each named theme renders with, for form controls and scrollbars
THEME_SCHEMES: dict[Theme, str] = {
    Theme.LIGHT: "light",
    Theme.DARK: "dark",
    Theme.SOLARIZED_LIGHT: "light",
    Theme.SOLARIZED_DARK: "dark",
    Theme.GRUVBOX_LIGHT: "light",
    Theme.GRUVBOX_DARK: "dark",
    Theme.ALUCARD: "light",
    Theme.DRACULA: "dark",
}


def device_theme(request: Request) -> Theme | None:
    """Return this device's theme cookie as a `Theme`, or `None` if absent or invalid."""
    try:
        return Theme(request.cookies.get(THEME_COOKIE, ""))
    except ValueError:
        return None


def resolve_theme(request: Request) -> Theme:
    """Return the device's theme, else the logged-in viewer's account theme, else system."""
    theme = device_theme(request)
    if theme is not None:
        return theme
    # set by the current_viewer dependency; absent on routes without it
    viewer: Viewer | None = getattr(request.state, "viewer", None)
    if viewer is not None:
        return viewer.preferences.theme
    return Theme.SYSTEM


def set_theme_cookie(response: Response, theme: Theme, settings: Settings) -> None:
    response.set_cookie(
        THEME_COOKIE,
        theme.value,
        max_age=THEME_COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=not settings.is_local,
        samesite=SAME_SITE,
    )


def clear_theme_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        THEME_COOKIE,
        path="/",
        httponly=True,
        secure=not settings.is_local,
        samesite=SAME_SITE,
    )
