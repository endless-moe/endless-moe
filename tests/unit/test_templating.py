from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import get_settings
from endless_moe.main import app
from endless_moe.templating import templates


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
