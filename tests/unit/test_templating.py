from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import get_settings
from endless_moe.main import app
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.templating import ModTab, mod_tab_current, mod_tabs, shows_mod_section, templates
from tests.unit.builders import make_viewer


@pytest.fixture
def fresh_settings() -> Iterator[None]:
    """Clear the cached settings so that the app reads the environment set by the test."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_age_filter() -> None:
    template = templates.env.from_string("{{ then | age }}")

    assert template.render(then=datetime.now(UTC) - timedelta(hours=2)) == "2 hours ago"


def test_invite_code_filter() -> None:
    template = templates.env.from_string("{{ code | invite_code }}")

    assert template.render(code="ABCDEFGHJKMNPQR") == "ABCDE-FGHJK-MNPQR"


@pytest.mark.usefixtures("fresh_settings")
def test_site_name_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SITE_NAME", "Test Site")

    text = TestClient(app).get("/no-such-page").text

    assert " - Test Site</title>" in text
    assert '<a class="site-header-logo" href="/">Test Site</a>' in text
    assert "endless.moe" not in text


@pytest.mark.usefixtures("fresh_settings")
def test_source_link_commit_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GIT_COMMIT", raising=False)

    text = TestClient(app).get("/no-such-page").text

    assert '<a href="https://github.com/endless-moe/endless-moe">Source code</a>' in text


@pytest.mark.usefixtures("fresh_settings")
@pytest.mark.parametrize(
    ("commit", "href"),
    [
        ("", "https://github.com/endless-moe/endless-moe"),
        (
            "0123456789abcdef0123456789abcdef01234567",
            "https://github.com/endless-moe/endless-moe/tree/0123456789abcdef0123456789abcdef01234567",
        ),
    ],
    ids=["empty", "set"],
)
def test_source_link(monkeypatch: pytest.MonkeyPatch, commit: str, href: str) -> None:
    monkeypatch.setenv("GIT_COMMIT", commit)

    text = TestClient(app).get("/no-such-page").text

    assert f'<a href="{href}">Source code</a>' in text


def test_tag_globals_registered() -> None:
    for name in ["tag_kind", "concealing_tags", "covers", "gate_label"]:
        assert name in templates.env.globals


@pytest.mark.parametrize(
    ("theme", "scheme", "color"),
    [
        ("dark", "dark", "#24272c"),
        ("dracula", "dark", "#343746"),
        ("solarized-light", "light", "#eee8d5"),
    ],
)
def test_theme_named(theme: str, scheme: str, color: str) -> None:
    text = TestClient(app, cookies={"theme": theme}).get("/no-such-page").text

    assert f'<html lang="en" data-theme="{theme}">' in text
    assert f'<meta name="color-scheme" content="{scheme}">' in text
    assert text.count('name="theme-color"') == 1
    assert f'<meta name="theme-color" content="{color}">' in text


def test_display_cookies_unset() -> None:
    text = TestClient(app).get("/no-such-page").text

    assert '<html lang="en">' in text
    assert "data-width" not in text
    assert '<meta name="color-scheme" content="light dark">' in text
    assert text.count('name="theme-color"') == 2
    light = '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#eee">'
    dark = '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#24272c">'
    assert light in text
    assert dark in text


def test_theme_tampered_cookie_not_rendered() -> None:
    value = 'x"><b>'
    text = TestClient(app, cookies={"theme": value}).get("/no-such-page").text

    assert '<html lang="en">' in text
    assert '<meta name="color-scheme" content="light dark">' in text
    assert value not in text


def test_page_width_cookie_rendered() -> None:
    text = TestClient(app, cookies={"page_width": "wide"}).get("/no-such-page").text

    assert '<html lang="en" data-width="wide">' in text


@pytest.mark.parametrize("value", ["WIDE", ""])
def test_page_width_invalid_cookie_narrow(value: str) -> None:
    text = TestClient(app, cookies={"page_width": value}).get("/no-such-page").text

    assert '<html lang="en">' in text
    assert "data-width" not in text


def test_page_width_tampered_cookie_not_rendered() -> None:
    value = 'x"><b>'
    text = TestClient(app, cookies={"page_width": value}).get("/no-such-page").text

    assert '<html lang="en">' in text
    assert "data-width" not in text
    assert value not in text


@pytest.mark.parametrize(
    ("viewer", "tabs"),
    [
        (
            make_viewer(is_admin=True),
            [
                ModTab("Log", "/mod/log"),
                ModTab("Modmail", "/mod/mail", "/mod/mail/", "unread_modmail"),
                ModTab("Reports", "/mod/reports", "/mod/reports/", "open_reports"),
                ModTab("Tags", "/mod/tags", "/mod/tags/"),
                ModTab("Moderators", "/moderators"),
            ],
        ),
        (
            make_viewer(Grant.TAGS_MANAGE),
            [
                ModTab("Log", "/mod/log"),
                ModTab("Tags", "/mod/tags", "/mod/tags/"),
                ModTab("Moderators", "/moderators"),
            ],
        ),
        (
            make_viewer(Grant.MODMAIL),
            [
                ModTab("Modmail", "/mod/mail", "/mod/mail/", "unread_modmail"),
                ModTab("Moderators", "/moderators"),
            ],
        ),
        (
            make_viewer(Grant.EDIT_TAGS),
            [ModTab("Log", "/mod/log"), ModTab("Moderators", "/moderators")],
        ),
    ],
    ids=["admin", "tags", "modmail", "edit tags"],
)
def test_mod_tabs(viewer: Viewer, tabs: list[ModTab]) -> None:
    assert mod_tabs(viewer) == tabs


@pytest.mark.parametrize(
    ("path", "current"),
    [
        ("/mod/log", "/mod/log"),
        ("/mod/mail", "/mod/mail"),
        ("/mod/mail/abc123", "/mod/mail"),
        ("/mod/reports/reasons", "/mod/reports"),
        ("/mod/reports/reply/x", "/mod/reports"),
        ("/mod/tags", "/mod/tags"),
        ("/mod/tags/ab12", "/mod/tags"),
        ("/moderators", "/moderators"),
        ("/mod/logx", None),
    ],
)
def test_mod_tab_current(path: str, current: str | None) -> None:
    assert mod_tab_current(mod_tabs(make_viewer(is_admin=True)), path) == current


@pytest.mark.parametrize(
    ("viewer", "shown"),
    [
        (make_viewer(is_admin=True), True),
        (make_viewer(Grant.MODMAIL), True),
        (make_viewer(), False),
        (make_viewer(Grant.ALL, banned=True), False),
        (make_viewer(is_admin=True, banned=True), False),
    ],
)
def test_shows_mod_section(viewer: Viewer, shown: bool) -> None:
    assert shows_mod_section(viewer) is shown
