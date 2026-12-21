import unicodedata
from datetime import datetime
from enum import StrEnum
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AnyUrl, TypeAdapter, UrlConstraints, ValidationError
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, false, func
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.lib.url_slug import title_url_slug
from endless_moe.models.base import (
    Base,
    EditableMixin,
    IdMixin,
    RemovableMixin,
    SlugMixin,
    SoftDeleteMixin,
    TimestampMixin,
)
from endless_moe.models.group import Group
from endless_moe.models.tags import TAGS_MAX_COUNT, tag_kind
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer

TITLE_MAX_LENGTH = 500
LINK_MAX_LENGTH = 2000
TEXT_MAX_LENGTH = 50_000

# the control characters (Unicode category Cc) text may contain; Postgres can't store NUL
_TEXT_CONTROLS = frozenset("\n\t")

# WHATWG URL parsing (pydantic-core), fixes instead of rejecting
# strips tabs, line breaks and NUL, drops extra slashes after the scheme,
# lowercases and punycodes the host, percent-encodes the path, adds "/" for an empty path
_LINK_ADAPTER: TypeAdapter[AnyUrl] = TypeAdapter(
    Annotated[AnyUrl, UrlConstraints(allowed_schemes=["http", "https"], host_required=True)]
)


def _has_control(value: str, allowed: frozenset[str] = frozenset()) -> bool:
    return any(unicodedata.category(c) == "Cc" and c not in allowed for c in value)


def validate_title(value: str) -> None:
    """Raise `ValueError` if `value` is not a legal title. Checks only; trim before calling."""
    if not value.strip():
        raise ValueError("Titles can't be blank.")
    if len(value) > TITLE_MAX_LENGTH:
        raise ValueError(f"Titles may not exceed {TITLE_MAX_LENGTH} characters.")
    if _has_control(value):
        raise ValueError("Titles can't contain line breaks or control characters.")


def validate_link(value: str) -> str:
    """
    Return `value` as a canonical http or https URL; raise `ValueError` if it isn't one.

    Store the returned form, not input `value`. The length limit applies to the returned form,
    which percent-encoding can make longer than `value`.
    """
    try:
        link = str(_LINK_ADAPTER.validate_python(value))
    except ValidationError as error:
        if error.errors()[0]["type"] == "url_scheme":
            raise ValueError("Links must be http or https URLs.") from None
        raise ValueError("Links must be valid URLs with a host.") from None
    if len(link) > LINK_MAX_LENGTH:
        raise ValueError(f"Links may not exceed {LINK_MAX_LENGTH} characters.")
    return link


def validate_text(value: str) -> None:
    """Raise `ValueError` if `value` is too long or has control characters besides `\\n`, `\\t`."""
    if len(value) > TEXT_MAX_LENGTH:
        raise ValueError(f"Text may not exceed {TEXT_MAX_LENGTH} characters.")
    if _has_control(value, _TEXT_CONTROLS):
        raise ValueError("Text can't contain control characters other than tabs and line breaks.")


class DistinguishedAs(StrEnum):
    """The capacity a post or comment was distinguished in, recorded at the action."""

    MODERATOR = "moderator"
    ADMIN = "admin"


# the label beside the author's name on a distinguished item, and in log lines
DISTINGUISHED_AS_LABELS: dict[DistinguishedAs, str] = {
    DistinguishedAs.MODERATOR: "Moderator",
    DistinguishedAs.ADMIN: "Admin",
}


class Post(
    IdMixin, SlugMixin, TimestampMixin, SoftDeleteMixin, RemovableMixin, EditableMixin, Base
):
    __tablename__ = "posts"

    # 32^5 is about 33 million; a collision only lengthens that one slug
    slug_length = 5

    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="RESTRICT"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # NULL only after being purged
    title: Mapped[str | None] = mapped_column(String(TITLE_MAX_LENGTH))
    link: Mapped[str | None] = mapped_column(String(LINK_MAX_LENGTH))
    # Markdown source
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when submitted; NULL when `text` is, otherwise NULL renders live on view
    text_html: Mapped[str | None] = mapped_column(Text)
    # plain-text preview of `text` (`plain_excerpt`), set with `text_html`; NULL when `text` is
    excerpt: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    # tag locking: set only by grant-holder tag edits; the author's edit must keep every
    # pinned tag and may not add a barred one
    pinned_tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    barred_tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    # only holders of `post.lock` and admins may comment while set; the reason is on the
    # `mod_actions` row
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # set with `deleted_at` when an admin deleted the post; the `mod_actions` row names the admin
    admin_deleted: Mapped[bool] = mapped_column(server_default=false())
    # a `DistinguishedAs` value, or NULL when not distinguished; no check constraint, so adding a
    # value only needs enum update
    distinguished_as: Mapped[str | None] = mapped_column(String)
    # the later of `created_at` and the newest `created_at` among the comments that count as
    # activity; equals `created_at` within the insert's transaction
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # comments not deleted and not removed, at any depth
    comment_count: Mapped[int] = mapped_column(server_default="0")

    # async sessions can't lazy-load; "raise" makes a missing eager load fail at the access
    group: Mapped[Group] = relationship(lazy="raise")
    user: Mapped[User] = relationship(lazy="raise", foreign_keys="Post.user_id")
    removed_by: Mapped[User | None] = relationship(lazy="raise", foreign_keys="Post.removed_by_id")

    __table_args__ = (
        CheckConstraint(sql_text("length(trim(title)) > 0"), name="title_not_blank"),
        CheckConstraint(
            sql_text("(removed_at IS NULL) = (removed_by_id IS NULL)"),
            name="removed_by_with_removed_at",
        ),
        CheckConstraint(
            sql_text("removal_reason IS NULL OR removed_at IS NOT NULL"),
            name="removal_reason_needs_removal",
        ),
        CheckConstraint(
            sql_text("title IS NOT NULL OR deleted_at IS NOT NULL"), name="content_until_deleted"
        ),
        CheckConstraint(
            sql_text("NOT admin_deleted OR deleted_at IS NOT NULL"),
            name="admin_deleted_needs_deleted",
        ),
        CheckConstraint(sql_text(f"length(text) <= {TEXT_MAX_LENGTH}"), name="text_length"),
        CheckConstraint(sql_text(f"cardinality(tags) <= {TAGS_MAX_COUNT}"), name="tags_count"),
        Index("ix_posts_tags", "tags", postgresql_using="gin"),
    )

    @property
    def url_path(self) -> str:
        """
        Canonical path of the post's page, slugless once deleted or removed; needs `group`
        loaded.
        """
        path = f"/~{self.group.path}/{self.slug}"
        # a purged post's title is NULL, and a purged post is always deleted
        if self.deleted_at is not None or self.removed_at is not None or self.title is None:
            return path
        title_slug = title_url_slug(self.title)
        return f"{path}/{title_slug}" if title_slug else path

    def visible_to(self, viewer: Viewer | None) -> bool:
        """
        Return whether `viewer` may see the post's content.

        Purged: nobody. Deleted: admins only. Removed: the author, holders of
        `Grant.POST_REMOVE`, and admins. Otherwise everyone.
        """
        if self.title is None:
            return False
        if self.deleted_at is not None:
            return viewer is not None and viewer.is_admin
        if self.removed_at is not None:
            return viewer is not None and (
                viewer.id == self.user_id or viewer.may(Grant.POST_REMOVE)
            )
        return True

    def entry_gate_tags(self, viewer: Viewer) -> list[str]:
        """
        Return the post's tags that gate a comment shown apart from the post, as on the
        bookmarks, notifications and user pages: the post's own gate, which its author doesn't see.
        For a post `viewer` can't see, only the bare kinds ("spoiler", "nsfw"), since the post
        page hides its sub-tags.
        """
        if self.user_id == viewer.id:
            return []
        if not self.visible_to(viewer):
            return sorted({kind for tag in self.tags if (kind := tag_kind(tag)) is not None})
        return self.tags

    @property
    def excerpt_cut(self) -> bool:
        """Whether `excerpt` was cut short of the full text."""
        return self.excerpt is not None and self.excerpt.endswith("…")

    @property
    def markdown_id_prefix(self) -> str:
        """Prefix for element ids in the rendered text, unique per post."""
        return f"post-{self.slug}"

    @property
    def link_domain(self) -> str | None:
        """Host of `link`, lowercase, without a leading "www."; `None` without a link."""
        if self.link is None:
            return None
        return (urlsplit(self.link).hostname or "").removeprefix("www.")


# defined after the class: the mixin columns only exist on the mapped class
Index("ix_posts_created_at_id", Post.created_at.desc(), Post.id.desc())
Index("ix_posts_group_id_created_at_id", Post.group_id, Post.created_at.desc(), Post.id.desc())
Index("ix_posts_last_activity_at_id", Post.last_activity_at.desc(), Post.id.desc())
Index(
    "ix_posts_group_id_last_activity_at_id",
    Post.group_id,
    Post.last_activity_at.desc(),
    Post.id.desc(),
)
Index("ix_posts_comment_count_id", Post.comment_count.desc(), Post.id.desc())
Index(
    "ix_posts_group_id_comment_count_id", Post.group_id, Post.comment_count.desc(), Post.id.desc()
)
