from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import get_settings
from endless_moe.main import app
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.templating import ModTab, mod_tab_current, mod_tabs, shows_mod_section, templates


def test_age_filter() -> None:
    template = templates.env.from_string("{{ then | age }}")

    assert template.render(then=datetime.now(UTC) - timedelta(hours=2)) == "2 hours ago"


def test_invite_code_filter() -> None:
    template = templates.env.from_string("{{ code | invite_code }}")

    assert template.render(code="ABCDEFGHJKMNPQR") == "ABCDE-FGHJK-MNPQR"


def test_site_name_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SITE_NAME", "Test Site")
    get_settings.cache_clear()
    try:
        # the 404 page renders base.html without loading the user
        text = TestClient(app).get("/no-such-page").text
    finally:
        get_settings.cache_clear()

    assert " - Test Site</title>" in text
    assert '<a class="site-header-logo" href="/">Test Site</a>' in text
    assert "endless.moe" not in text


@pytest.mark.parametrize("git_commit", ["", None])
def test_source_link_without_commit(
    monkeypatch: pytest.MonkeyPatch, git_commit: str | None
) -> None:
    if git_commit is None:
        monkeypatch.delenv("GIT_COMMIT", raising=False)
    else:
        monkeypatch.setenv("GIT_COMMIT", git_commit)
    get_settings.cache_clear()
    try:
        text = TestClient(app).get("/no-such-page").text
    finally:
        get_settings.cache_clear()

    assert '<a href="https://github.com/endless-moe/endless-moe">Source code</a>' in text


def test_source_link_with_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    commit = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setenv("GIT_COMMIT", commit)
    get_settings.cache_clear()
    try:
        text = TestClient(app).get("/no-such-page").text
    finally:
        get_settings.cache_clear()

    link = f'<a href="https://github.com/endless-moe/endless-moe/tree/{commit}">Source code</a>'
    assert link in text


def test_tag_globals_registered() -> None:
    for name in ["tag_kind", "concealing_tags", "covers", "gate_label"]:
        assert name in templates.env.globals


def test_theme_forced_dark() -> None:
    # the 404 page renders base.html without loading the user
    text = TestClient(app, cookies={"theme": "dark"}).get("/no-such-page").text

    assert '<html lang="en" data-theme="dark">' in text
    assert '<meta name="color-scheme" content="dark">' in text
    assert text.count('name="theme-color"') == 1
    assert '<meta name="theme-color" content="#24272c">' in text


def test_theme_named_dark() -> None:
    text = TestClient(app, cookies={"theme": "dracula"}).get("/no-such-page").text

    assert '<html lang="en" data-theme="dracula">' in text
    assert '<meta name="color-scheme" content="dark">' in text
    assert text.count('name="theme-color"') == 1
    assert '<meta name="theme-color" content="#343746">' in text


def test_theme_named_light() -> None:
    text = TestClient(app, cookies={"theme": "solarized-light"}).get("/no-such-page").text

    assert '<html lang="en" data-theme="solarized-light">' in text
    assert '<meta name="color-scheme" content="light">' in text
    assert '<meta name="theme-color" content="#eee8d5">' in text


def test_theme_system() -> None:
    text = TestClient(app).get("/no-such-page").text

    assert '<html lang="en">' in text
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


def test_page_width_narrow_omitted() -> None:
    text = TestClient(app).get("/no-such-page").text

    assert "data-width" not in text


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


def _viewer(*grants: str, is_admin: bool = False, banned: bool = False) -> Viewer:
    return Viewer(
        id=1,
        username="Someone",
        is_admin=is_admin,
        grants=frozenset(grants),
        ban=ViewerBan(id=1, expires_at=None) if banned else None,
    )


@pytest.mark.parametrize(
    ("viewer", "hrefs"),
    [
        (_viewer(is_admin=True), ["/mod/log", "/mod/mail", "/mod/reports", "/moderators"]),
        (_viewer("modmail"), ["/mod/mail", "/moderators"]),
        (_viewer("post.edit_tags"), ["/mod/log", "/moderators"]),
    ],
)
def test_mod_tabs(viewer: Viewer, hrefs: list[str]) -> None:
    assert [tab.href for tab in mod_tabs(viewer)] == hrefs


def test_mod_tabs_labels_and_counts() -> None:
    assert mod_tabs(_viewer(is_admin=True)) == [
        ModTab("Log", "/mod/log"),
        ModTab("Modmail", "/mod/mail", "/mod/mail/", "unread_modmail"),
        ModTab("Reports", "/mod/reports", "/mod/reports/", "open_reports"),
        ModTab("Moderators", "/moderators"),
    ]


@pytest.mark.parametrize(
    ("path", "current"),
    [
        ("/mod/log", "/mod/log"),
        ("/mod/mail", "/mod/mail"),
        ("/mod/mail/abc123", "/mod/mail"),
        ("/mod/reports/reasons", "/mod/reports"),
        ("/mod/reports/reply/x", "/mod/reports"),
        ("/moderators", "/moderators"),
        ("/mod/logx", None),
    ],
)
def test_mod_tab_current(path: str, current: str | None) -> None:
    assert mod_tab_current(mod_tabs(_viewer(is_admin=True)), path) == current


@pytest.mark.parametrize(
    ("viewer", "shown"),
    [
        (_viewer(is_admin=True), True),
        (_viewer("modmail"), True),
        (_viewer(), False),
        (_viewer("all", banned=True), False),
        (_viewer(is_admin=True, banned=True), False),
    ],
)
def test_shows_mod_section(viewer: Viewer, shown: bool) -> None:
    assert shows_mod_section(viewer) is shown
