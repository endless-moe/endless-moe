"""Readable URL segments made from titles; decorative, never used to look anything up."""

from slugify import slugify

TITLE_URL_SLUG_MAX_LENGTH = 100


def title_url_slug(title: str) -> str:
    """
    Return `title` as a lowercase, underscore-separated URL segment; `""` if nothing is left.

    Letters in any script are kept. Longer results are cut at the last underscore within
    `TITLE_URL_SLUG_MAX_LENGTH`, or at the limit if there is none.
    """
    return slugify(
        title,
        allow_unicode=True,
        separator="_",
        max_length=TITLE_URL_SLUG_MAX_LENGTH,
        word_boundary=True,
    )
