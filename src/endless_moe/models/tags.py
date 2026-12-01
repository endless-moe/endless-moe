"""Tag rules shared by posts and comments."""

import unicodedata
from typing import Literal

TAG_MAX_LENGTH = 200
TAGS_MAX_COUNT = 10

type TagKind = Literal["spoiler", "nsfw"]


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


def tag_kind(tag: str) -> TagKind | None:
    """Return the concealing kind of `tag` from its first `.`-segment, or `None`."""
    match tag.split(".", 1)[0]:
        case "spoiler":
            return "spoiler"
        case "nsfw":
            return "nsfw"
        case _:
            return None


def concealing_tags(tags: list[str]) -> list[str]:
    """Return the tags in `tags` that have a concealing kind, in input order."""
    return [tag for tag in tags if tag_kind(tag) is not None]


def covers(post_tags: list[str], comment_tags: list[str]) -> bool:
    """
    Return whether a post with `post_tags` covers a comment with `comment_tags`.

    A comment with a bare `spoiler` tag is never covered. Otherwise it is covered when every
    concealing tag on it is also on the post; a comment with no concealing tags is covered.
    """
    if "spoiler" in comment_tags:
        return False
    return all(tag in post_tags for tag in concealing_tags(comment_tags))


def gate_label(tags: list[str]) -> str:
    """
    Return the gate summary label for the concealing tags `tags`, e.g. "Spoiler: a, b · NSFW".

    Each kind shows its sub-tags in input order, or its bare name when it has none; a bare tag
    alongside sub-tags adds "+ general", since the content may go beyond the named sub-tags.
    Spoiler comes before NSFW.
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
