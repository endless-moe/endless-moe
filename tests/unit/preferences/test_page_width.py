from pathlib import Path

import pytest
from fastapi import Request, Response

import endless_moe
from endless_moe.config import Settings
from endless_moe.models.user_preferences import PageWidth
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.preferences.page_width import (
    clear_page_width_cookie,
    device_page_width,
    resolve_page_width,
    set_page_width_cookie,
)


def _request(cookie: str | None = None, viewer_page_width: PageWidth | None = None) -> Request:
    headers = [(b"cookie", cookie.encode())] if cookie is not None else []
    request = Request({"type": "http", "headers": headers})
    if viewer_page_width is not None:
        request.state.viewer = Viewer(
            id=7,
            username="MyUser",
            is_admin=False,
            grants=frozenset(),
            ban=None,
            preferences=Preferences(page_width=viewer_page_width),
        )
    return request


def _css_block(selector: str) -> str:
    css = (Path(endless_moe.__file__).parent / "static/css/main.css").read_text()
    start = css.find(f"{selector} {{")
    assert start != -1, f"{selector} missing from main.css"
    return css[start : css.index("}", start)]


def test_device_page_width_valid() -> None:
    assert device_page_width(_request("page_width=wide")) == PageWidth.WIDE


@pytest.mark.parametrize("cookie", ["page_width=WIDE", "page_width=huge", "page_width="])
def test_device_page_width_invalid_ignored(cookie: str) -> None:
    assert device_page_width(_request(cookie)) is None


def test_resolve_cookie_beats_account() -> None:
    request = _request("page_width=narrow", viewer_page_width=PageWidth.FULL)
    assert resolve_page_width(request) == PageWidth.NARROW


def test_resolve_account_without_cookie() -> None:
    assert resolve_page_width(_request(viewer_page_width=PageWidth.WIDE)) == PageWidth.WIDE


def test_resolve_no_viewer_attr() -> None:
    assert resolve_page_width(_request()) == PageWidth.NARROW


@pytest.mark.parametrize("environment", ["production", "local"])
def test_set_page_width_cookie_attributes(environment: str) -> None:
    settings = Settings(database_url="", redis_url="", environment=environment)
    response = Response()

    set_page_width_cookie(response, PageWidth.FULL, settings)

    header = response.headers["set-cookie"]
    assert header.startswith("page_width=full;")
    for attribute in ["Max-Age=31536000", "Path=/", "HttpOnly", "SameSite=lax"]:
        assert attribute in header
    assert ("Secure" in header) == (environment == "production")


@pytest.mark.parametrize("environment", ["production", "local"])
def test_clear_page_width_cookie(environment: str) -> None:
    settings = Settings(database_url="", redis_url="", environment=environment)
    response = Response()

    clear_page_width_cookie(response, settings)

    header = response.headers["set-cookie"]
    assert header.startswith('page_width="";')
    for attribute in ["Max-Age=0", "Path=/", "HttpOnly", "SameSite=lax"]:
        assert attribute in header
    assert ("Secure" in header) == (environment == "production")


def test_css_width_blocks() -> None:
    assert "--main-max-width: 87.5rem;" in _css_block(':root[data-width="wide"]')
    assert "--main-max-width: 1000rem;" in _css_block(':root[data-width="full"]')
    root = _css_block(":root")
    assert "--main-max-width: 50rem;" in root
    assert "--text-max-width: 48rem;" in root
