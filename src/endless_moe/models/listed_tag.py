"""The curated list of tags that posts can have."""

from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from sqlalchemy import DateTime, String, false
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base, IdMixin, SlugMixin, TimestampMixin
from endless_moe.models.tags import (
    SERIES_TAG,
    TAG_MAX_LENGTH,
    TAGS_MAX_COUNT,
    tag_kind,
    validate_tags,
)

# in degrees. 15 to 60 are too close to the colors of `spoiler` and `nsfw`
TAG_HUES: tuple[int, ...] = (0, *range(75, 360, 15))
TAG_DESCRIPTION_MAX_LENGTH = 200
# can't be listed or added to posts, and neither can its sub-tags
RESERVED_ROOT = "domain"

type Blocked = Literal["retired", "mod_only"]


def validate_listed_path(path: str) -> None:
    """Check a tag for the list. It has to be normalized already."""
    validate_tags([path])
    root = path.split(".", 1)[0]
    if tag_kind(root) is not None:
        raise ValueError(f'"{root}" is built in and can\'t be listed.')
    if root == RESERVED_ROOT:
        raise ValueError(f'"{RESERVED_ROOT}" is reserved.')
    # listed tags get converted to `ltree` paths for matching. punctuation is lost there, so two
    # different tags could become the same path
    if not all(c.isalpha() or c.isdecimal() or c in " ." for c in path):
        raise ValueError('Use only letters, digits and spaces, with "." before a sub-tag.')


class ListedTag(IdMixin, SlugMixin, TimestampMixin, Base):
    """
    A tag that can be added to posts.

    Retiring a tag also blocks its sub-tags. Posts that already have one keep it.
    """

    __tablename__ = "listed_tags"

    slug_length = 4

    # normalized, with "." between the parts. never changes
    path: Mapped[str] = mapped_column(String(TAG_MAX_LENGTH), unique=True, index=True)
    description: Mapped[str | None] = mapped_column(String(TAG_DESCRIPTION_MAX_LENGTH))
    # one of `TAG_HUES`. NULL uses the closest parent's. no CHECK so changing the set doesn't need
    # a migration
    hue: Mapped[int | None]
    # accepts sub-tags that aren't on the list
    any_subtag: Mapped[bool] = mapped_column(server_default=false())
    # also applies to its sub-tags
    mod_only: Mapped[bool] = mapped_column(server_default=false())
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TagList:
    """The rules for adding and coloring tags. Needs every listed tag, including retired ones."""

    def __init__(self, tags: Iterable[ListedTag]) -> None:
        # comparing whole parts puts sub-tags right after their parent. as plain text, "fan work"
        # would come between "fan" and "fan.x"
        self.tags = sorted(tags, key=lambda tag: tag.path.split("."))
        self._by_path = {tag.path: tag for tag in self.tags}

    def get(self, path: str) -> ListedTag | None:
        return self._by_path.get(path)

    def _listed_on_path(self, tag: str) -> list[ListedTag]:
        """Get `tag` and its parents, closest first. The ones that aren't listed are left out."""
        parts = tag.split(".")
        paths = (".".join(parts[:end]) for end in range(len(parts), 0, -1))
        return [self._by_path[path] for path in paths if path in self._by_path]

    def closest_parent(self, tag: str) -> ListedTag | None:
        """Get the closest listed parent. The tag itself doesn't count."""
        return next((listed for listed in self._listed_on_path(tag) if listed.path != tag), None)

    def blocked(self, path: str, *, may_add_any: bool) -> Blocked | None:
        """
        Get why a listed tag shouldn't be offered, counting its parents.

        `may_add_any` is for users who can add any tag to posts. Retired tags aren't offered to
        them either.
        """
        listed = self._listed_on_path(path)
        if any(parent.retired_at is not None for parent in listed):
            return "retired"
        if not may_add_any and any(parent.mod_only for parent in listed):
            return "mod_only"
        return None

    def error(self, tag: str) -> str | None:
        """
        Explain why a normalized tag can't be added to a post. None if it can.

        Users who can add any tag aren't bound by this.
        """
        if tag_kind(tag) is not None:
            return None
        listed = self._listed_on_path(tag)
        blocked = self.blocked(tag, may_add_any=False)
        if not listed or blocked == "retired":
            return f'Tag "{tag}" isn\'t on the tag list.'
        closest = listed[0]
        if closest.path != tag and not closest.any_subtag:
            subtag = tag.removeprefix(f"{closest.path}.")
            return f'"{closest.path}" has no sub-tag "{subtag}".'
        if blocked == "mod_only":
            return f'Only moderators can add the tag "{tag}".'
        return None

    def input_data(self, *, may_add_any: bool) -> dict[str, object]:
        """
        Build the JSON data that tag fields use for suggestions, colors and messages.

        Retired tags are included because posts can still have them.
        """
        return {
            "any_tag": may_add_any,
            "max_count": TAGS_MAX_COUNT,
            "max_length": TAG_MAX_LENGTH,
            "title_parent": SERIES_TAG,
            "tags": [
                {
                    "path": tag.path,
                    "description": tag.description,
                    "hue": self.hue(tag.path),
                    "any_subtag": tag.any_subtag,
                    "blocked": self.blocked(tag.path, may_add_any=may_add_any),
                }
                for tag in self.tags
            ],
        }

    def hue(self, tag: str) -> int | None:
        """Get the hue of a tag or of its closest parent that has one."""
        return next(
            (listed.hue for listed in self._listed_on_path(tag) if listed.hue is not None), None
        )

    def hue_parent(self, path: str) -> str | None:
        """Get the closest parent with a hue. The tag itself doesn't count."""
        return next(
            (
                listed.path
                for listed in self._listed_on_path(path)
                if listed.path != path and listed.hue is not None
            ),
            None,
        )

    def retired_parent(self, path: str) -> str | None:
        """Get the closest retired parent. The tag itself doesn't count."""
        return next(
            (
                listed.path
                for listed in self._listed_on_path(path)
                if listed.path != path and listed.retired_at is not None
            ),
            None,
        )
