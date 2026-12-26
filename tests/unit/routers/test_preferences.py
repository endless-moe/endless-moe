from collections.abc import Iterator
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_preference_service
from endless_moe.main import app
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.services.preferences import PreferenceService

ACCOUNT_BUTTON = '<button class="btn" type="submit" name="action" value="account">'


@pytest.fixture
def preference_service(client: TestClient) -> Iterator[MagicMock]:
    mock: MagicMock = create_autospec(PreferenceService, instance=True)
    app.dependency_overrides[get_preference_service] = lambda: mock
    yield mock


def test_theme_device_sets_cookie(client: TestClient, preference_service: MagicMock) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "dark", "action": "device", "next": "/posts?sort=new"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/posts?sort=new"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("theme=dark;")
    assert "Max-Age=31536000" in cookie
    assert "HttpOnly" in cookie
    preference_service.set_theme.assert_not_called()


def test_theme_device_named_sets_cookie(client: TestClient, preference_service: MagicMock) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "gruvbox-dark", "action": "device", "next": "/"}
    )

    assert response.status_code == 303
    assert response.headers["set-cookie"].startswith("theme=gruvbox-dark;")
    preference_service.set_theme.assert_not_called()


def test_theme_device_default_clears_cookie(
    client: TestClient, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "default", "action": "device", "next": "/"}
    )

    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("theme=")
    assert "Max-Age=0" in cookie


def test_theme_device_system_sets_cookie(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "system", "action": "device", "next": "/"}
    )

    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("theme=system;")
    assert "Max-Age=31536000" in cookie
    preference_service.set_theme.assert_not_called()


def test_theme_account_system_saves(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "system", "action": "account", "next": "/"}
    )

    assert response.status_code == 303
    preference_service.set_theme.assert_awaited_once_with(logged_in, Theme.SYSTEM)
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_theme_account_saves_and_clears_cookie(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/theme",
        data={"theme": "light", "action": "account", "next": "/settings/display"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/display"
    preference_service.set_theme.assert_awaited_once_with(logged_in, Theme.LIGHT)
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_theme_account_named_saves(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "alucard", "action": "account", "next": "/"}
    )

    assert response.status_code == 303
    preference_service.set_theme.assert_awaited_once_with(logged_in, Theme.ALUCARD)


def test_theme_account_default_noop(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "default", "action": "account", "next": "/"}
    )

    assert response.status_code == 303
    assert "set-cookie" not in response.headers
    preference_service.set_theme.assert_not_called()


def test_theme_account_logged_out_noop(client: TestClient, preference_service: MagicMock) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "dark", "action": "account", "next": "/"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "set-cookie" not in response.headers
    preference_service.set_theme.assert_not_called()


def test_theme_invalid_value_noop(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    for action in ("device", "account"):
        response = client.post(
            "/preferences/theme", data={"theme": "blue", "action": action, "next": "/"}
        )

        assert response.status_code == 303
        assert "set-cookie" not in response.headers
    preference_service.set_theme.assert_not_called()


@pytest.mark.parametrize(
    "next_url", ["//evil.example/", "https://evil.example/", "/\\evil.example", "", "posts"]
)
def test_theme_next_rejected(
    client: TestClient, preference_service: MagicMock, next_url: str
) -> None:
    response = client.post(
        "/preferences/theme", data={"theme": "dark", "action": "device", "next": next_url}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_footer_control_logged_out(client: TestClient) -> None:
    text = client.get("/login").text

    footer = text[text.index('<footer id="site-footer">') :]
    assert '<form class="theme-control" method="post" action="/preferences/theme">' in footer
    assert '<input type="hidden" name="next" value="/login">' in footer
    assert '<option value="default" selected>Default</option>' in footer
    assert '<option value="system">System</option>' in footer
    assert '<option value="light">Light</option>' in footer
    assert '<option value="dark">Dark</option>' in footer
    assert '<select name="theme" data-auto-submit>' in footer
    assert '<input type="hidden" name="action" value="device">' in footer
    assert '<noscript><button class="btn" type="submit">Save</button></noscript>' in footer
    assert ACCOUNT_BUTTON not in footer


def test_footer_control_device_theme_selected(client: TestClient) -> None:
    client.cookies.set("theme", "light")

    text = client.get("/login").text

    assert '<option value="default">Default</option>' in text
    assert '<option value="light" selected>Light</option>' in text


def test_auto_submit_script_loaded(client: TestClient) -> None:
    script = '<script src="http://testserver/static/js/auto-submit.js" defer></script>'
    assert script in client.get("/login").text


def test_footer_control_logged_in(client: TestClient, auth: MagicMock) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=None,
        preferences=Preferences(theme=Theme.DARK),
    )

    text = client.get("/", params={"sort": "new"}).text

    footer = text[text.index('<footer id="site-footer">') :]
    assert '<option value="default" selected>Default (account: Dark)</option>' in footer
    assert '<input type="hidden" name="next" value="/?sort=new">' in footer
    # the account button is only on /settings: the footer select submits as soon as it changes
    assert ACCOUNT_BUTTON not in footer


def test_page_width_account_rendered(client: TestClient, auth: MagicMock) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=None,
        preferences=Preferences(page_width=PageWidth.FULL),
    )

    assert '<html lang="en" data-width="full">' in client.get("/").text


def test_page_width_device_sets_cookie(client: TestClient, preference_service: MagicMock) -> None:
    response = client.post(
        "/preferences/page-width",
        data={"page_width": "wide", "action": "device", "next": "/posts?sort=new"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/posts?sort=new"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("page_width=wide;")
    assert "Max-Age=31536000" in cookie
    assert "HttpOnly" in cookie
    preference_service.set_page_width.assert_not_called()


def test_page_width_device_default_clears_cookie(
    client: TestClient, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/page-width", data={"page_width": "default", "action": "device", "next": "/"}
    )

    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("page_width=")
    assert "Max-Age=0" in cookie


def test_page_width_device_narrow_sets_cookie(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/page-width", data={"page_width": "narrow", "action": "device", "next": "/"}
    )

    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("page_width=narrow;")
    assert "Max-Age=31536000" in cookie
    preference_service.set_page_width.assert_not_called()


def test_page_width_account_saves_and_clears_cookie(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/page-width",
        data={"page_width": "full", "action": "account", "next": "/settings/display"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/display"
    preference_service.set_page_width.assert_awaited_once_with(logged_in, PageWidth.FULL)
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_page_width_account_default_noop(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/page-width", data={"page_width": "default", "action": "account", "next": "/"}
    )

    assert response.status_code == 303
    assert "set-cookie" not in response.headers
    preference_service.set_page_width.assert_not_called()


def test_page_width_account_logged_out_noop(
    client: TestClient, preference_service: MagicMock
) -> None:
    response = client.post(
        "/preferences/page-width", data={"page_width": "wide", "action": "account", "next": "/"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "set-cookie" not in response.headers
    preference_service.set_page_width.assert_not_called()


def test_page_width_invalid_value_noop(
    client: TestClient, logged_in: Viewer, preference_service: MagicMock
) -> None:
    for action in ("device", "account"):
        response = client.post(
            "/preferences/page-width", data={"page_width": "huge", "action": action, "next": "/"}
        )

        assert response.status_code == 303
        assert "set-cookie" not in response.headers
    preference_service.set_page_width.assert_not_called()


@pytest.mark.parametrize(
    "next_url", ["//evil.example/", "https://evil.example/", "/\\evil.example", "", "posts"]
)
def test_page_width_next_rejected(
    client: TestClient, preference_service: MagicMock, next_url: str
) -> None:
    response = client.post(
        "/preferences/page-width", data={"page_width": "wide", "action": "device", "next": next_url}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_footer_width_control_logged_out(client: TestClient) -> None:
    text = client.get("/login").text

    footer = text[text.index('<footer id="site-footer">') :]
    footer = footer[footer.index('<form class="page-width-control"') :]
    footer = footer[: footer.index("</form>")]
    assert '<form class="page-width-control" method="post" action="/preferences/page-width">' in (
        footer
    )
    assert '<input type="hidden" name="next" value="/login">' in footer
    assert '<option value="default" selected>Default</option>' in footer
    assert '<option value="narrow">Narrow</option>' in footer
    assert '<option value="wide">Wide</option>' in footer
    assert '<option value="full">Full</option>' in footer
    assert '<select name="page_width" data-auto-submit>' in footer
    assert '<input type="hidden" name="action" value="device">' in footer
    assert '<noscript><button class="btn" type="submit">Save</button></noscript>' in footer
    assert ACCOUNT_BUTTON not in footer


def test_footer_width_control_logged_in(client: TestClient, auth: MagicMock) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=None,
        preferences=Preferences(page_width=PageWidth.WIDE),
    )

    text = client.get("/").text

    footer = text[text.index('<footer id="site-footer">') :]
    assert '<option value="default" selected>Default (account: Wide)</option>' in footer
    assert ACCOUNT_BUTTON not in footer


def test_footer_width_control_device_selected(client: TestClient) -> None:
    client.cookies.set("page_width", "full")

    text = client.get("/login").text

    footer = text[text.index('<form class="page-width-control"') :]
    assert '<option value="default">Default</option>' in footer
    assert '<option value="full" selected>Full</option>' in footer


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
        # saved only as a pair of offered values
        ({"home_sort": "new"}, None),
        ({"home_period": "7d"}, None),
        ({"home_sort": "votes", "home_period": "7d"}, None),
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
