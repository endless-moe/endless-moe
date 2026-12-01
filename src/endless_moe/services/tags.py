"""Tag input normalization, shared by posts and comments."""

import unicodedata


def normalize_tags(raw: str) -> list[str]:
    """
    Return the tags in `raw`, one per line, in first-seen order without duplicates.

    Each is NFKC-normalized and lowercased, with `_` read as a space, whitespace runs in each
    `.`-separated part collapsed to one space, and the parts trimmed. A first part `spoilers`
    becomes `spoiler`. Blank lines are dropped.
    """
    tags: list[str] = []
    for line in raw.splitlines():
        folded = unicodedata.normalize("NFKC", line).lower().replace("_", " ")
        parts = [" ".join(part.split()) for part in folded.split(".")]
        if parts[0] == "spoilers":
            parts[0] = "spoiler"
        tag = ".".join(parts)
        if tag and tag not in tags:
            tags.append(tag)
    return tags
