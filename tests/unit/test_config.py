import pytest
from pydantic import ValidationError

from endless_moe.config import Settings


@pytest.mark.parametrize(
    ("value", "site_url", "site_host"),
    [
        ("https://endless.moe", "https://endless.moe", "endless.moe"),
        ("https://endless.moe/", "https://endless.moe", "endless.moe"),
        ("http://localhost:8000", "http://localhost:8000", "localhost"),
        ("https://Endless.MOE", "https://Endless.MOE", "endless.moe"),
    ],
)
def test_site_url_accepted(value: str, site_url: str, site_host: str) -> None:
    settings = Settings(site_url=value)

    assert settings.site_url == site_url
    assert settings.site_host == site_host


@pytest.mark.parametrize(
    "value",
    [
        "endless.moe",
        "ftp://endless.moe",
        "https://",
        "https://endless.moe/app",
        "https://endless.moe?x=1",
        "https://endless.moe#top",
        "https://endless.moe?",
        "https://endless.moe#",
        "https://user:pw@endless.moe",
        "https://endless.moe:port",
    ],
)
def test_site_url_rejected(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(site_url=value)


def test_site_url_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SITE_URL")

    with pytest.raises(ValidationError, match="site_url"):
        Settings()
