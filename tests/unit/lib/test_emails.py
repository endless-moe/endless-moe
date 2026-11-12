import pytest

from endless_moe.lib.emails import EMAIL_MAX_LENGTH, is_valid_email, normalize_email


def test_normalize_email() -> None:
    assert normalize_email("  Me@Example.COM \n") == "me@example.com"


@pytest.mark.parametrize("value", ["a@b.co", "first.last+tag@sub.example.org"])
def test_is_valid_email_accepts(value: str) -> None:
    assert is_valid_email(value)


def test_is_valid_email_accepts_max_length() -> None:
    value = "a" * (EMAIL_MAX_LENGTH - len("@b.co")) + "@b.co"

    assert len(value) == 254
    assert is_valid_email(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "a",
        "@b.co",
        "a@",
        "a@b",
        "a@@b.co",
        "a@b@c.co",
        "a b@c.co",
        "a\x00@b.co",
        "a@.co",
        "a@b.",
        "a" * (EMAIL_MAX_LENGTH + 1 - len("@b.co")) + "@b.co",
    ],
)
def test_is_valid_email_rejects(value: str) -> None:
    assert not is_valid_email(value)
