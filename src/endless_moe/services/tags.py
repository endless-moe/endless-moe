"""Tags on posts and comments."""

import unicodedata

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.tag_list import list_listed_tags
from endless_moe.models.listed_tag import RESERVED_ROOT, TagList
from endless_moe.models.tags import tag_kind, validate_tags
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer


def normalize_tags(raw: str) -> list[str]:
    """
    Clean up tags entered one per line, dropping blanks and repeats.

    The parts of a tag are separated by `.` and an underscore counts as a space. Extra spaces
    around and inside each part are removed.
    """
    tags: list[str] = []
    # normalizeTag in static/js/tag-input.js has to do the same to each line
    for line in raw.splitlines():
        folded = unicodedata.normalize("NFKC", line).lower().replace("_", " ")
        parts = [" ".join(part.split()) for part in folded.split(".")]
        if parts[0] == "spoilers":
            parts[0] = "spoiler"
        tag = ".".join(parts)
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def parse_tag(raw: str) -> str:
    """Normalize and check text that has to be exactly one tag. The tag list isn't checked."""
    tags = normalize_tags(raw)
    if len(tags) != 1:
        raise ValueError("Enter one tag.")
    validate_tags(tags)
    return tags[0]


async def added_post_tags_error(
    session: AsyncSession, *, actor: Viewer, old: list[str], new: list[str]
) -> str | None:
    """
    Explain why `actor` can't change a post's tags from `old` to `new`. None if they can.

    Tags in `old` stay valid even if they aren't on the tag list anymore. Holders of
    `Grant.EDIT_TAGS` can add any tag that isn't under `RESERVED_ROOT`.
    """
    added = [tag for tag in new if tag not in old]
    if actor.may(Grant.EDIT_TAGS):
        added = [tag for tag in added if tag.split(".", 1)[0] == RESERVED_ROOT]
    if not added:
        return None
    tag_list = TagList(await list_listed_tags(session))
    errors = (tag_list.error(tag) for tag in added)
    return next((error for error in errors if error is not None), None)


def added_comment_tags_error(*, old: list[str], new: list[str]) -> str | None:
    """
    Explain why a comment's tags can't change from `old` to `new`. None if they can.

    Comments from before this rule can have other tags. Those stay valid.
    """
    if all(tag in old or tag_kind(tag) is not None for tag in new):
        return None
    return "Comments can only have spoiler and NSFW tags."
