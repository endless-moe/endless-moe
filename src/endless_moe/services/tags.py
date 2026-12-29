"""Tags on posts and comments."""

import unicodedata


def normalize_tags(raw: str) -> list[str]:
    """
    Clean up tags entered one per line, dropping blanks and repeats.

    The parts of a tag are separated by `.` and an underscore counts as a space. Extra spaces
    around and inside each part are removed.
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
