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


def test_mail_backend_defaults_to_none() -> None:
    assert Settings().mail_backend == "none"


def test_mail_backend_console_allowed_locally() -> None:
    assert Settings(mail_backend="console", environment="local").mail_backend == "console"


def test_mail_backend_console_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="console"):
        Settings(mail_backend="console", environment="production")


def test_mail_backend_resend_accepted() -> None:
    settings = Settings(mail_backend="resend", resend_api_key="re_secret")

    assert settings.mail_backend == "resend"
    assert "re_secret" not in repr(settings)


def test_mail_backend_resend_needs_key() -> None:
    with pytest.raises(ValidationError, match="resend_api_key"):
        Settings(mail_backend="resend")


@pytest.mark.parametrize("mail_from", [None, ""])
def test_mail_sender_default(mail_from: str | None) -> None:
    settings = Settings(
        site_name="endless.moe", site_url="https://Endless.MOE:8443", mail_from=mail_from
    )

    assert settings.mail_sender == '"endless.moe" <noreply@endless.moe>'


def test_mail_sender_override() -> None:
    settings = Settings(mail_from="Site <hello@mail.site.test>")

    assert settings.mail_sender == "Site <hello@mail.site.test>"


def test_recovery_limits_default() -> None:
    settings = Settings()

    assert settings.email_confirm_send_limit == 5
    assert settings.reset_ip_limit == 10
    assert settings.reset_username_limit == 3


def test_conversation_user_limit_default() -> None:
    assert Settings().conversation_user_limit == 10


def test_report_user_limit_default() -> None:
    assert Settings().report_user_limit == 100


def test_reauth_failure_limit_default() -> None:
    assert Settings().reauth_failure_limit == 6


def test_no_per_form_reauth_limits() -> None:
    assert "email_change_failure_limit" not in Settings.model_fields
    assert "delete_account_failure_limit" not in Settings.model_fields
