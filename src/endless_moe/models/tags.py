"""Tag rules shared by posts and comments."""

import unicodedata
from typing import Literal

TAG_MAX_LENGTH = 200
TAGS_MAX_COUNT = 10
# sub-tags of this one are titles, e.g. "series.frieren"
SERIES_TAG = "series"

type TagKind = Literal["spoiler", "nsfw"]


def _tag_character(c: str) -> bool:
    # letters, marks, numbers, punctuation and symbols. a plain space is the only whitespace
    return c == " " or unicodedata.category(c)[0] in "LMNPS"


def validate_tags(tags: list[str]) -> None:
    """Check tags that already went through `services.tags.normalize_tags`."""
    if len(tags) > TAGS_MAX_COUNT:
        raise ValueError(f"At most {TAGS_MAX_COUNT} tags.")
    for tag in tags:
        if len(tag) > TAG_MAX_LENGTH:
            raise ValueError(f'Tag "{tag}" is over {TAG_MAX_LENGTH} characters.')
        if any(not part or part != part.strip(" ") for part in tag.split(".")):
            raise ValueError(f'Tag "{tag}" has an empty part; use "." only between words.')
        if not all(_tag_character(c) for c in tag):
            raise ValueError(f'Tag "{tag}" contains control, format, or whitespace characters.')


def tag_kind(tag: str) -> TagKind | None:
    """Get the kind of a spoiler or NSFW tag or of its sub-tags. None for any other tag."""
    match tag.split(".", 1)[0]:
        case "spoiler":
            return "spoiler"
        case "nsfw":
            return "nsfw"
        case _:
            return None


def concealing_tags(tags: list[str]) -> list[str]:
    return [tag for tag in tags if tag_kind(tag) is not None]


def series_titles(tags: list[str]) -> list[str]:
    prefix = f"{SERIES_TAG}."
    return [tag.removeprefix(prefix) for tag in tags if tag.startswith(prefix)]


def covers(post_tags: list[str], comment_tags: list[str]) -> bool:
    """
    Check whether a post's spoiler and NSFW tags include all of a comment's.

    A comment with a bare `spoiler` tag is never covered, even if the post has it too.
    """
    if "spoiler" in comment_tags:
        return False
    return all(tag in post_tags for tag in concealing_tags(comment_tags))


def gate_label(tags: list[str]) -> str:
    """
    Summarize spoiler and NSFW tags for a gate, e.g. "Spoiler: a, b · NSFW".

    A bare tag next to sub-tags adds "+ general" because the content may go beyond the sub-tags.
    """
    sections: list[str] = []
    for kind, name in (("spoiler", "Spoiler"), ("nsfw", "NSFW")):
        kind_tags = [tag for tag in tags if tag_kind(tag) == kind]
        scoped = [tag.split(".", 1)[1] for tag in kind_tags if "." in tag]
        if scoped:
            general = " + general" if kind in kind_tags else ""
            sections.append(f"{name}: {', '.join(scoped)}{general}")
        elif kind_tags:
            sections.append(name)
    return " · ".join(sections)
