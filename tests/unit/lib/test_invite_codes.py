import pytest

from endless_moe.lib.invite_codes import (
    INVITE_CODE_ALPHABET,
    INVITE_CODE_LENGTH,
    format_invite_code,
    generate_invite_code,
    normalize_invite_code,
)


def test_generated_codes_use_alphabet_and_length() -> None:
    for _ in range(100):
        code = generate_invite_code()
        assert len(code) == INVITE_CODE_LENGTH == 15
        assert set(code) <= set(INVITE_CODE_ALPHABET)


def test_generated_codes_differ() -> None:
    assert len({generate_invite_code() for _ in range(100)}) == 100


def test_alphabet_has_no_ambiguous_characters() -> None:
    assert not set("0O1I") & set(INVITE_CODE_ALPHABET)
    assert len(INVITE_CODE_ALPHABET) == 32


@pytest.mark.parametrize(
    "raw",
    [
        "ABCDEFGHJKMNPQR",
        "abcde-fghjk-mnpqr",
        " ABCDE FGHJK MNPQR ",
        "ABCDE—FGHJK—MNPQR",
    ],
)
def test_normalize_accepts(raw: str) -> None:
    assert normalize_invite_code(raw) == "ABCDEFGHJKMNPQR"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "-----",
        "ABCDEFGHJKMNPQ",
        "ABCDEFGHJKMNPQRS",
        # 14 characters without the NULs
        "ABCDE\x00FGHJK\x00MNPQ",
        "A" * 1000,
        # 14 characters without the 0, which isn't in the alphabet
        "0BCDEFGHJKMNPQR",
    ],
)
def test_normalize_rejects(raw: str) -> None:
    assert normalize_invite_code(raw) is None


def test_format() -> None:
    assert format_invite_code("ABCDEFGHJKMNPQR") == "ABCDE-FGHJK-MNPQR"
