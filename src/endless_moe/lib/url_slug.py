"""Readable URL segments made from titles. They're never used to look anything up."""

from slugify import slugify

TITLE_URL_SLUG_MAX_LENGTH = 100


def title_url_slug(title: str) -> str:
    """
    Convert a title to a lowercase URL segment. Empty if nothing is left.

    Letters in any script are kept. Long results are cut at an underscore if possible.
    """
    return slugify(
        title,
        allow_unicode=True,
        separator="_",
        max_length=TITLE_URL_SLUG_MAX_LENGTH,
        word_boundary=True,
    )
