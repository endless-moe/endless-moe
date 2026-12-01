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
