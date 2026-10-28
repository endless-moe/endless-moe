"""Tag rules shared by posts and comments."""

import unicodedata

TAG_MAX_LENGTH = 200
TAGS_MAX_COUNT = 10


def _tag_character(c: str) -> bool:
    # letters, marks, numbers, punctuation, symbols; the only whitespace is a plain space
    return c == " " or unicodedata.category(c)[0] in "LMNPS"


def validate_tags(tags: list[str]) -> None:
    """
    Raise `ValueError` if `tags` breaks a tag rule; the message names the first offending tag.

    Checks only; `services.tags.normalize_tags` lowercases, trims and dedupes before this.
    """
    if len(tags) > TAGS_MAX_COUNT:
        raise ValueError(f"At most {TAGS_MAX_COUNT} tags.")
    for tag in tags:
        if len(tag) > TAG_MAX_LENGTH:
            raise ValueError(f'Tag "{tag}" is over {TAG_MAX_LENGTH} characters.')
        if any(not part or part != part.strip(" ") for part in tag.split(".")):
            raise ValueError(f'Tag "{tag}" has an empty part; use "." only between words.')
        if not all(_tag_character(c) for c in tag):
            raise ValueError(f'Tag "{tag}" contains control, format, or whitespace characters.')
