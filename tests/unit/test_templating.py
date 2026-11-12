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
