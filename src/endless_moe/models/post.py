import unicodedata
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AnyUrl, TypeAdapter, UrlConstraints, ValidationError
from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.lib.url_slug import title_url_slug
from endless_moe.models.base import Base, IdMixin, SlugMixin, TimestampMixin
from endless_moe.models.group import Group
from endless_moe.models.user import User

TITLE_MAX_LENGTH = 500
LINK_MAX_LENGTH = 2000
TEXT_MAX_LENGTH = 50_000
TAG_MAX_LENGTH = 200
TAGS_MAX_COUNT = 10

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


def _tag_character(c: str) -> bool:
    # letters, marks, numbers, punctuation, symbols; the only whitespace is a plain space
    return c == " " or unicodedata.category(c)[0] in "LMNPS"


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


def validate_tags(tags: list[str]) -> None:
    """
    Raise `ValueError` if `tags` breaks a tag rule; the message names the first offending tag.

    Checks only; `services.posts.normalize_tags` lowercases, trims and dedupes before this.
    """
    if len(tags) > TAGS_MAX_COUNT:
        raise ValueError(f"Posts may have at most {TAGS_MAX_COUNT} tags.")
    for tag in tags:
        if len(tag) > TAG_MAX_LENGTH:
            raise ValueError(f'Tag "{tag}" is over {TAG_MAX_LENGTH} characters.')
        if any(not part or part != part.strip(" ") for part in tag.split(".")):
            raise ValueError(f'Tag "{tag}" has an empty part; use "." only between words.')
        if not all(_tag_character(c) for c in tag):
            raise ValueError(f'Tag "{tag}" contains control, format, or whitespace characters.')


class Post(IdMixin, SlugMixin, TimestampMixin, Base):
    __tablename__ = "posts"

    # 32^5 is about 33 million; a collision only lengthens that one slug
    slug_length = 5

    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="RESTRICT"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    title: Mapped[str] = mapped_column(String(TITLE_MAX_LENGTH))
    link: Mapped[str | None] = mapped_column(String(LINK_MAX_LENGTH))
    # Markdown source
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when submitted; NULL when `text` is, otherwise NULL renders live on view
    text_html: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))

    # async sessions can't lazy-load; "raise" makes a missing eager load fail at the access
    group: Mapped[Group] = relationship(lazy="raise")
    user: Mapped[User] = relationship(lazy="raise")

    __table_args__ = (
        CheckConstraint(sql_text("length(trim(title)) > 0"), name="title_not_blank"),
        CheckConstraint(sql_text(f"length(text) <= {TEXT_MAX_LENGTH}"), name="text_length"),
        CheckConstraint(sql_text(f"cardinality(tags) <= {TAGS_MAX_COUNT}"), name="tags_count"),
        Index("ix_posts_tags", "tags", postgresql_using="gin"),
    )

    @property
    def url_path(self) -> str:
        """Canonical path of the post's page; needs `group` loaded."""
        path = f"/~{self.group.path}/{self.slug}"
        title_slug = title_url_slug(self.title)
        return f"{path}/{title_slug}" if title_slug else path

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
