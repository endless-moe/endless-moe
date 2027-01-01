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
    VotableMixin,
)
from endless_moe.models.group import Group
from endless_moe.models.tags import TAGS_MAX_COUNT, tag_kind
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer

TITLE_MAX_LENGTH = 500
LINK_MAX_LENGTH = 2000
# the longest name DNS allows. the domain index can fail to save posts if hosts are much longer
HOST_MAX_LENGTH = 253
TEXT_MAX_LENGTH = 50_000

# the only control characters text can contain. Postgres can't store NUL
_TEXT_CONTROLS = frozenset("\n\t")

# these end the host in a URL or separate it from the other parts. the brackets around an IPv6
# address aren't part of `Post.link_domain` either
_NOT_IN_DOMAINS = frozenset("/\\?#@[]")

# pydantic follows the WHATWG URL rules, which fix a bad URL instead of rejecting it. it strips
# tabs, line breaks and NUL, drops extra slashes after the scheme, lowercases and punycodes the
# host, percent-encodes the path and adds "/" for an empty path
_LINK_ADAPTER: TypeAdapter[AnyUrl] = TypeAdapter(
    Annotated[AnyUrl, UrlConstraints(allowed_schemes=["http", "https"], host_required=True)]
)


def _has_control(value: str, allowed: frozenset[str] = frozenset()) -> bool:
    return any(unicodedata.category(c) == "Cc" and c not in allowed for c in value)


def validate_title(value: str) -> None:
    """Check a title that's already trimmed."""
    if not value.strip():
        raise ValueError("Titles can't be blank.")
    if len(value) > TITLE_MAX_LENGTH:
        raise ValueError(f"Titles may not exceed {TITLE_MAX_LENGTH} characters.")
    if _has_control(value):
        raise ValueError("Titles can't contain line breaks or control characters.")


def validate_link(value: str) -> str:
    """
    Check a link and return it in its canonical form, which is the one to store.

    Percent-encoding can make it longer than `value`. The length limit applies to the result.
    """
    try:
        link = str(_LINK_ADAPTER.validate_python(value))
    except ValidationError as error:
        if error.errors()[0]["type"] == "url_scheme":
            raise ValueError("Links must be http or https URLs.") from None
        raise ValueError("Links must be valid URLs with a host.") from None
    if len(link) > LINK_MAX_LENGTH:
        raise ValueError(f"Links may not exceed {LINK_MAX_LENGTH} characters.")
    if len(urlsplit(link).hostname or "") > HOST_MAX_LENGTH:
        raise ValueError(f"The domain in a link may not exceed {HOST_MAX_LENGTH} characters.")
    return link


def _plain_host(host: str) -> str:
    """
    Remove "www." from the start of a host and dots from its end.

    A plain host stays the same. The site's links and forms contain plain hosts, which are parsed
    again when they're used. That's why a repeated "www." is removed as a whole.
    """
    # browsers open "example.com." as "example.com". a host of only dots stays as it is
    host = host.rstrip(".") or host
    # in "www.com" the "www" is the domain's name and not a prefix
    while host.startswith("www.") and "." in (rest := host.removeprefix("www.")):
        host = rest
    return host


def validate_domain(value: str) -> str:
    """Check a domain to look for and return it in the form that `Post.link_domain` has."""
    domain = _plain_host(value.strip().lower())
    if not domain:
        raise ValueError("Domains can't be blank.")
    if len(domain) > LINK_MAX_LENGTH:
        raise ValueError(f"Domains may not exceed {LINK_MAX_LENGTH} characters.")
    if _has_control(domain) or any(c.isspace() or c in _NOT_IN_DOMAINS for c in domain):
        raise ValueError("Domains can't contain spaces, control characters or URL separators.")
    return domain


def validate_text(value: str) -> None:
    """Check a text whose line breaks are already normalized."""
    if len(value) > TEXT_MAX_LENGTH:
        raise ValueError(f"Text may not exceed {TEXT_MAX_LENGTH} characters.")
    if _has_control(value, _TEXT_CONTROLS):
        raise ValueError("Text can't contain control characters other than tabs and line breaks.")


class DistinguishedAs(StrEnum):
    """The role someone had when they distinguished a post or comment."""

    MODERATOR = "moderator"
    ADMIN = "admin"


# shown next to the author's name and in the logs
DISTINGUISHED_AS_LABELS: dict[DistinguishedAs, str] = {
    DistinguishedAs.MODERATOR: "Moderator",
    DistinguishedAs.ADMIN: "Admin",
}


class Post(
    IdMixin,
    SlugMixin,
    TimestampMixin,
    SoftDeleteMixin,
    RemovableMixin,
    EditableMixin,
    VotableMixin,
    Base,
):
    __tablename__ = "posts"

    # 32^5 is about 33 million. a collision only makes that one slug longer
    slug_length = 5

    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="RESTRICT"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # NULL only after being purged
    title: Mapped[str | None] = mapped_column(String(TITLE_MAX_LENGTH))
    link: Mapped[str | None] = mapped_column(String(LINK_MAX_LENGTH))
    # Markdown source
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when saved. if only this is NULL, it's rendered on each view
    text_html: Mapped[str | None] = mapped_column(Text)
    # plain-text preview of `text`. NULL if there's nothing to show
    excerpt: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    # tags a mod added, which the author can't remove, and tags a mod removed, which they can't add
    pinned_tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    barred_tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    # while set, only admins and holders of `Grant.POST_LOCK` can comment. the reason is on the
    # `mod_actions` row
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # True if an admin deleted someone else's post. the `mod_actions` row says who
    admin_deleted: Mapped[bool] = mapped_column(server_default=false())
    # a `DistinguishedAs` value or NULL. no CHECK so adding one doesn't need a migration
    distinguished_as: Mapped[str | None] = mapped_column(String)
    # when the newest comment that counts as activity was posted. same as `created_at` if there are
    # none. see `refresh_post_activity`
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # deleted and removed comments don't count
    comment_count: Mapped[int] = mapped_column(server_default="0")

    # async sessions can't lazy-load. "raise" makes a missing eager load fail at the access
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
        """Canonical path, without the title if deleted or removed. Needs `group` loaded."""
        path = f"/~{self.group.path}/{self.slug}"
        # the title check is for mypy. only deleted posts can have a NULL title
        if self.deleted_at is not None or self.removed_at is not None or self.title is None:
            return path
        title_slug = title_url_slug(self.title)
        return f"{path}/{title_slug}" if title_slug else path

    def visible_to(self, viewer: Viewer | None) -> bool:
        """Check whether `viewer` can see the content. Nobody can once it's purged."""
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
        Get the post tags to gate a comment with when it's shown outside the post's page.

        Empty for the post's author. If `viewer` can't see the post, it's only "spoiler" and "nsfw"
        because the sub-tags are hidden from them.
        """
        if self.user_id == viewer.id:
            return []
        if not self.visible_to(viewer):
            return sorted({kind for tag in self.tags if (kind := tag_kind(tag)) is not None})
        return self.tags

    @property
    def excerpt_cut(self) -> bool:
        """Whether the text is longer than `excerpt`."""
        return self.excerpt is not None and self.excerpt.endswith("…")

    @property
    def markdown_id_prefix(self) -> str:
        """Prefix that keeps element ids in the rendered text unique on the page."""
        return f"post-{self.slug}"

    @property
    def link_domain(self) -> str | None:
        """Host of `link` without "www." at the start or a dot at the end."""
        # the SQL function `link_host` finds the host for the domain filter. both have to give the
        # same result or the domain shown on a post wouldn't find it
        if self.link is None:
            return None
        return _plain_host(urlsplit(self.link).hostname or "")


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
Index("ix_posts_vote_count_id", Post.vote_count.desc(), Post.id.desc())
Index("ix_posts_group_id_vote_count_id", Post.group_id, Post.vote_count.desc(), Post.id.desc())
# for the tag and domain filters. the SQL functions turn a tag or a reversed host into an `ltree`
# path, so one query finds a tag with its sub-tags or a domain with its subdomains. they replace the
# characters that `ltree` refuses, such as the ":" and "!" in titles. an index on the result updates
# itself when `tags` or `link` changes. a column would store the same data twice.
# after changing a function, rebuild the index that uses it. rebuild both after moving to a database
# image with another libc because its locale decides which characters count as letters
Index("ix_posts_tag_paths", func.tag_paths(Post.tags), postgresql_using="gist")
Index(
    "ix_posts_link_domain_path",
    func.domain_path(func.link_host(Post.link)),
    postgresql_using="gist",
)
