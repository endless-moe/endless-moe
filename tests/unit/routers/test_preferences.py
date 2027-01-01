from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_preference_service
from endless_moe.main import app
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.services.preferences import PreferenceService
from tests.unit.builders import make_viewer
from tests.unit.mocks import reused_autospec
from tests.unit.routers.pages import page_part

ACCOUNT_BUTTON = '<button class="btn" type="submit" name="action" value="account">'


@pytest.fixture
def preference_service() -> MagicMock:
    return reused_autospec(PreferenceService)


@pytest.fixture
def client(client: TestClient, preference_service: MagicMock) -> TestClient:
    app.dependency_overrides[get_preference_service] = lambda: preference_service
    return client


def _footer(html: str) -> str:
    return page_part(html, '<footer id="site-footer">', "</footer>")


def _control(html: str, css_class: str) -> str:
    """Return the footer form with the class `css_class`."""
    return page_part(_footer(html), f'<form class="{css_class}"', "</form>")


@pytest.mark.parametrize(
    ("path", "data", "cookie_start"),
    [
        ("/preferences/theme", {"theme": "dark"}, "theme=dark;"),
        ("/preferences/theme", {"theme": "gruvbox-dark"}, "theme=gruvbox-dark;"),
        ("/preferences/page-width", {"page_width": "wide"}, "page_width=wide;"),
    ],
)
def test_device_sets_cookie(
    client: TestClient,
    preference_service: MagicMock,
    path: str,
    data: dict[str, str],
    cookie_start: str,
) -> None:
    response = client.post(path, data={**data, "action": "device", "next": "/posts?sort=new"})

    assert response.status_code == 303
    assert response.headers["location"] == "/posts?sort=new"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(cookie_start)
    assert "Max-Age=31536000" in cookie
    assert "HttpOnly" in cookie
    assert preference_service.method_calls == []


# the site's defaults are stored like any other value
@pytest.mark.parametrize(
    ("path", "data", "cookie_start"),
    [
        ("/preferences/theme", {"theme": "system"}, "theme=system;"),
        ("/preferences/page-width", {"page_width": "narrow"}, "page_width=narrow;"),
    ],
)
def test_device_logged_in_sets_cookie(
    client: TestClient,
    logged_in: Viewer,
    preference_service: MagicMock,
    path: str,
    data: dict[str, str],
    cookie_start: str,
) -> None:
    response = client.post(path, data={**data, "action": "device", "next": "/"})

    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(cookie_start)
    assert "Max-Age=31536000" in cookie
    assert preference_service.method_calls == []


@pytest.mark.parametrize(
    ("path", "data", "cookie_start"),
    [
        ("/preferences/theme", {"theme": "default"}, "theme="),
        ("/preferences/page-width", {"page_width": "default"}, "page_width="),
    ],
)
def test_device_default_clears_cookie(
    client: TestClient, path: str, data: dict[str, str], cookie_start: str
) -> None:
    response = client.post(path, data={**data, "action": "device", "next": "/"})

    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(cookie_start)
    assert "Max-Age=0" in cookie


@pytest.mark.parametrize(
    ("path", "data", "method", "saved", "cookie_start"),
    [
        ("/preferences/theme", {"theme": "light"}, "set_theme", Theme.LIGHT, "theme="),
        ("/preferences/theme", {"theme": "system"}, "set_theme", Theme.SYSTEM, "theme="),
        ("/preferences/theme", {"theme": "alucard"}, "set_theme", Theme.ALUCARD, "theme="),
        (
            "/preferences/page-width",
            {"page_width": "full"},
            "set_page_width",
            PageWidth.FULL,
            "page_width=",
        ),
    ],
)
def test_account_saves_and_clears_cookie(
    client: TestClient,
    logged_in: Viewer,
    preference_service: MagicMock,
    path: str,
    data: dict[str, str],
    method: str,
    saved: Theme | PageWidth,
    cookie_start: str,
) -> None:
    response = client.post(path, data={**data, "action": "account", "next": "/settings/display"})

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/display"
    getattr(preference_service, method).assert_awaited_once_with(logged_in, saved)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(cookie_start)
    assert "Max-Age=0" in cookie


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/preferences/theme", {"theme": "default", "action": "account"}),
        ("/preferences/page-width", {"page_width": "default", "action": "account"}),
        # values not offered
        ("/preferences/theme", {"theme": "blue", "action": "device"}),
        ("/preferences/theme", {"theme": "blue", "action": "account"}),
        ("/preferences/page-width", {"page_width": "huge", "action": "device"}),
        ("/preferences/page-width", {"page_width": "huge", "action": "account"}),
    ],
)
def test_device_or_account_noop(
    client: TestClient,
    logged_in: Viewer,
    preference_service: MagicMock,
    path: str,
    data: dict[str, str],
) -> None:
    response = client.post(path, data={**data, "next": "/"})

    assert response.status_code == 303
    assert "set-cookie" not in response.headers
    assert preference_service.method_calls == []


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/preferences/theme", {"theme": "dark"}),
        ("/preferences/page-width", {"page_width": "wide"}),
    ],
)
def test_account_logged_out_noop(
    client: TestClient, preference_service: MagicMock, path: str, data: dict[str, str]
) -> None:
    response = client.post(path, data={**data, "action": "account", "next": "/"})

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "set-cookie" not in response.headers
    assert preference_service.method_calls == []


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/preferences/theme", {"theme": "dark"}),
        ("/preferences/page-width", {"page_width": "wide"}),
    ],
)
@pytest.mark.parametrize(
    "next_url", ["//evil.example/", "https://evil.example/", "/\\evil.example", "", "posts"]
)
def test_device_next_rejected(
    client: TestClient, path: str, data: dict[str, str], next_url: str
) -> None:
    response = client.post(path, data={**data, "action": "device", "next": next_url})

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_footer_controls_logged_out(client: TestClient) -> None:
    text = client.get("/login").text

    theme = _control(text, "theme-control")
    assert '<form class="theme-control" method="post" action="/preferences/theme">' in theme
    assert '<input type="hidden" name="next" value="/login">' in theme
    assert '<select name="theme" data-auto-submit>' in theme
    assert '<option value="default" selected>Default</option>' in theme
    assert '<option value="system">System</option>' in theme
    assert '<option value="light">Light</option>' in theme
    assert '<option value="dark">Dark</option>' in theme
    assert '<input type="hidden" name="action" value="device">' in theme
    assert '<noscript><button class="btn" type="submit">Save</button></noscript>' in theme
    width = _control(text, "page-width-control")
    assert (
        '<form class="page-width-control" method="post" action="/preferences/page-width">' in width
    )
    assert '<input type="hidden" name="next" value="/login">' in width
    assert '<select name="page_width" data-auto-submit>' in width
    assert '<option value="default" selected>Default</option>' in width
    assert '<option value="narrow">Narrow</option>' in width
    assert '<option value="wide">Wide</option>' in width
    assert '<option value="full">Full</option>' in width
    assert '<input type="hidden" name="action" value="device">' in width
    assert '<noscript><button class="btn" type="submit">Save</button></noscript>' in width
    assert ACCOUNT_BUTTON not in _footer(text)
    assert '<script src="http://testserver/static/js/auto-submit.js" defer></script>' in text


@pytest.mark.parametrize(
    ("cookie", "value", "css_class", "option"),
    [
        ("theme", "light", "theme-control", '<option value="light" selected>Light</option>'),
        (
            "page_width",
            "full",
            "page-width-control",
            '<option value="full" selected>Full</option>',
        ),
    ],
)
def test_footer_control_device_selected(
    client: TestClient, cookie: str, value: str, css_class: str, option: str
) -> None:
    client.cookies.set(cookie, value)

    control = _control(client.get("/login").text, css_class)

    assert '<option value="default">Default</option>' in control
    assert option in control


@pytest.mark.parametrize(
    ("preferences", "html_tag", "theme_label", "width_label"),
    [
        (
            Preferences(theme=Theme.DARK, page_width=PageWidth.WIDE),
            '<html lang="en" data-theme="dark" data-width="wide">',
            "Dark",
            "Wide",
        ),
        (
            Preferences(page_width=PageWidth.FULL),
            '<html lang="en" data-width="full">',
            "System",
            "Full",
        ),
    ],
)
def test_account_preferences_rendered(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    preferences: Preferences,
    html_tag: str,
    theme_label: str,
    width_label: str,
) -> None:
    log_in(make_viewer(preferences=preferences))

    text = client.get("/", params={"sort": "new"}).text

    assert html_tag in text
    theme = _control(text, "theme-control")
    assert f'<option value="default" selected>Default (account: {theme_label})</option>' in theme
    assert '<input type="hidden" name="next" value="/?sort=new">' in theme
    width = _control(text, "page-width-control")
    assert f'<option value="default" selected>Default (account: {width_label})</option>' in width
    # only /settings has this button. the footer select submits as soon as it changes
    assert ACCOUNT_BUTTON not in _footer(text)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # what the settings form sends: hidden "off", then "on" when the box is checked
        ("collapse_old_comments=off&collapse_old_comments=on", True),
        ("collapse_old_comments=off", False),
        # missing or not offered: the saved value stays
        ("", None),
        ("collapse_old_comments=yes", None),
    ],
)
def test_account_preferences_collapse_old_comments(
    client: TestClient,
    logged_in: Viewer,
    preference_service: MagicMock,
    body: str,
    expected: bool | None,
) -> None:
    response = client.post(
        "/preferences/account",
        content=f"{body}&next=%2Fsettings%2Fdisplay%23display",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/display#display"
    preference_service.set_account_preferences.assert_awaited_once_with(
        logged_in, collapse_old_comments=expected, home_view=None
    )


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"home_sort": "new", "home_period": "7d"}, ListingView(PostSort.NEW, ListingPeriod.WEEK)),
        (
            {"home_sort": "votes", "home_period": "7d"},
            ListingView(PostSort.VOTES, ListingPeriod.WEEK),
        ),
        # saved only as a pair of offered values
        ({"home_sort": "new"}, None),
        ({"home_period": "7d"}, None),
        ({"home_sort": "best", "home_period": "7d"}, None),
        ({"home_sort": "new", "home_period": "1y"}, None),
    ],
)
def test_account_preferences_home_view(
    client: TestClient,
    logged_in: Viewer,
    preference_service: MagicMock,
    data: dict[str, str],
    expected: ListingView | None,
) -> None:
    response = client.post("/preferences/account", data={**data, "next": "/?sort=new&period=7d"})

    assert response.status_code == 303
    assert response.headers["location"] == "/?sort=new&period=7d"
    preference_service.set_account_preferences.assert_awaited_once_with(
        logged_in, collapse_old_comments=None, home_view=expected
    )


def test_account_preferences_collapse_old_comments_logged_out_noop(
    client: TestClient, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/account",
        data={"collapse_old_comments": "on", "next": "/settings/display#display"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/display#display"
    preference_service.set_account_preferences.assert_not_called()


def test_account_preferences_collapse_old_comments_next_rejected(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post("/preferences/account", data={"next": "//evil.example"})

    assert response.headers["location"] == "/"
