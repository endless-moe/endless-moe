from pathlib import Path

import pytest
from fastapi import Request, Response

import endless_moe
from endless_moe.config import Settings
from endless_moe.models.user_preferences import Theme
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.preferences.theme import (
    THEME_COLORS,
    THEME_SCHEMES,
    clear_theme_cookie,
    device_theme,
    resolve_theme,
    set_theme_cookie,
)


def _request(cookie: str | None = None, viewer_theme: Theme | None = None) -> Request:
    headers = [(b"cookie", cookie.encode())] if cookie is not None else []
    request = Request({"type": "http", "headers": headers})
    if viewer_theme is not None:
        request.state.viewer = Viewer(
            id=7,
            username="MyUser",
            is_admin=False,
            grants=frozenset(),
            ban=None,
            preferences=Preferences(theme=viewer_theme),
        )
    return request


def test_device_theme_valid() -> None:
    assert device_theme(_request("theme=dark")) == Theme.DARK


@pytest.mark.parametrize(
    "cookie", ["theme=DARK", "theme=Dracula", "theme=SOLARIZED-DARK", "theme=blue", "theme="]
)
def test_device_theme_invalid_ignored(cookie: str) -> None:
    assert device_theme(_request(cookie)) is None


def test_theme_schemes_cover_every_named_theme() -> None:
    assert set(THEME_SCHEMES) == set(Theme) - {Theme.SYSTEM}
    assert set(THEME_SCHEMES.values()) == {"light", "dark"}


def test_theme_schemes_values() -> None:
    light = {Theme.LIGHT, Theme.SOLARIZED_LIGHT, Theme.GRUVBOX_LIGHT, Theme.ALUCARD}
    assert {t for t, s in THEME_SCHEMES.items() if s == "light"} == light


def test_theme_colors_cover_every_named_theme() -> None:
    assert set(THEME_COLORS) == set(Theme) - {Theme.SYSTEM}


def _css_block(selector: str) -> str:
    css = (Path(endless_moe.__file__).parent / "static/css/main.css").read_text()
    start = css.find(f"{selector} {{")
    assert start != -1, f"{selector} missing from main.css"
    return css[start : css.index("}", start)]


@pytest.mark.parametrize("theme", sorted(set(Theme) - {Theme.SYSTEM, Theme.LIGHT, Theme.DARK}))
def test_css_block_per_named_theme(theme: Theme) -> None:
    block = _css_block(f':root[data-theme="{theme.value}"]')
    assert f"color-scheme: {THEME_SCHEMES[theme]};" in block
    assert f"--background-secondary: {THEME_COLORS[theme]};" in block


def test_resolve_cookie_beats_account() -> None:
    assert resolve_theme(_request("theme=system", viewer_theme=Theme.DARK)) == Theme.SYSTEM


def test_resolve_account_without_cookie() -> None:
    assert resolve_theme(_request(viewer_theme=Theme.LIGHT)) == Theme.LIGHT


def test_resolve_no_viewer_attr() -> None:
    assert resolve_theme(_request()) == Theme.SYSTEM


@pytest.mark.parametrize("environment", ["production", "local"])
def test_set_theme_cookie_attributes(environment: str) -> None:
    settings = Settings(database_url="", redis_url="", environment=environment)
    response = Response()

    set_theme_cookie(response, Theme.DARK, settings)

    header = response.headers["set-cookie"]
    assert header.startswith("theme=dark;")
    for attribute in ["Max-Age=31536000", "Path=/", "HttpOnly", "SameSite=lax"]:
        assert attribute in header
    assert ("Secure" in header) == (environment == "production")


@pytest.mark.parametrize("environment", ["production", "local"])
def test_clear_theme_cookie(environment: str) -> None:
    settings = Settings(database_url="", redis_url="", environment=environment)
    response = Response()

    clear_theme_cookie(response, settings)

    header = response.headers["set-cookie"]
    assert header.startswith('theme="";')
    for attribute in ["Max-Age=0", "Path=/", "HttpOnly", "SameSite=lax"]:
        assert attribute in header
    assert ("Secure" in header) == (environment == "production")
