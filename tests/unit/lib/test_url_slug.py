import pytest

from endless_moe.lib.url_slug import TITLE_URL_SLUG_MAX_LENGTH, title_url_slug


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Hello, World!", "hello_world"),
        # U+2212 MINUS SIGN
        ("Re:Zero \u2212 Starting Life in Another World", "re_zero_starting_life_in_another_world"),
        ("呪術廻戦 第2期", "呪術廻戦_第2期"),
        ("Café & Crêpes", "café_crêpes"),
        # fullwidth "ABC", folded by NFKC
        ("\uff21\uff22\uff23", "abc"),
        ("snake_case  _ title", "snake_case_title"),
        ("  leading and trailing  ", "leading_and_trailing"),
        ("?!", ""),
        ("", ""),
    ],
)
def test_title_url_slug(title: str, slug: str) -> None:
    assert title_url_slug(title) == slug


def test_max_length_kept() -> None:
    title = "a" * TITLE_URL_SLUG_MAX_LENGTH

    assert title_url_slug(title) == title


def test_cut_at_last_separator() -> None:
    # 20 words and the separators between them are 99 characters
    assert title_url_slug("word " * 30) == "_".join(["word"] * 20)


def test_cut_at_separator_on_limit() -> None:
    assert title_url_slug("a" * TITLE_URL_SLUG_MAX_LENGTH + " b") == "a" * TITLE_URL_SLUG_MAX_LENGTH


def test_hard_cut_without_separator() -> None:
    assert title_url_slug("a" * 150) == "a" * TITLE_URL_SLUG_MAX_LENGTH


@pytest.mark.parametrize("title", ["_source", "__source__", " _x", "_", "Source"])
def test_title_url_slug_never_leading_underscore(title: str) -> None:
    # /~group/slug/_source is the source page, so "_source" can't be a title slug
    assert not title_url_slug(title).startswith("_")
