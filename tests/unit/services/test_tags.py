import pytest

from endless_moe.services.tags import normalize_tags


@pytest.mark.parametrize(
    ("raw", "tags"),
    [
        ("", []),
        ("Spoilers\r\nCross Game\r\n", ["spoiler", "cross game"]),
        ("  Studio . Kyoto   Animation  ", ["studio.kyoto animation"]),
        ("light_novel", ["light novel"]),
        # full-width letters, which NFKC folds to ASCII
        ("Ｆｒｉｅｒｅｎ", ["frieren"]),  # noqa: RUF001
        ("a\n\n   \nb", ["a", "b"]),
        ("dupe\nDUPE\nother\ndupe", ["dupe", "other"]),
        ("hero's party, quiet life", ["hero's party, quiet life"]),
        ("Spoilers.Frieren", ["spoiler.frieren"]),
        ("spoilers", ["spoiler"]),
        ("spoilers.frieren\nspoiler.frieren", ["spoiler.frieren"]),
        ("frieren.spoilers", ["frieren.spoilers"]),
        # left for validate_tags to refuse
        ("a..b\n.", ["a..b", "."]),
    ],
)
def test_normalize_tags(raw: str, tags: list[str]) -> None:
    assert normalize_tags(raw) == tags
