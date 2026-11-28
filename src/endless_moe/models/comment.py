from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import (
    REASON_MAX_LENGTH,
    Base,
    EditableMixin,
    IdMixin,
    RemovableMixin,
    SlugMixin,
    SoftDeleteMixin,
    TimestampMixin,
)
from endless_moe.models.post import TEXT_MAX_LENGTH, Post
from endless_moe.models.tags import TAGS_MAX_COUNT
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer


class Comment(
    IdMixin, SlugMixin, TimestampMixin, SoftDeleteMixin, RemovableMixin, EditableMixin, Base
):
    __tablename__ = "comments"

    # 32^6 is about 1 billion; a collision only lengthens that one slug
    slug_length = 6

    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # NULL for a top-level comment
    parent_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    # 0 for a top-level comment, otherwise the parent's depth + 1
    depth: Mapped[int] = mapped_column(SmallInteger)
    # Markdown source; NULL only after being purged
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when submitted; NULL renders live on view
    text_html: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
    # only holders of `comment.lock` and admins may reply to the comment while set
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # shown on the comment's "Locked" marker; set only with `locked_at`
    lock_reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH))
    # set with `deleted_at` when an admin deleted the comment; the `mod_actions` row names the
    # admin
    admin_deleted: Mapped[bool] = mapped_column(server_default=false())
    # a `DistinguishedAs` value, or NULL when not distinguished; no check constraint, so adding a
    # value only needs enum update
    distinguished_as: Mapped[str | None] = mapped_column(String)

    # async sessions can't lazy-load; "raise" makes a missing eager load fail at the access
    post: Mapped[Post] = relationship(lazy="raise")
    user: Mapped[User] = relationship(lazy="raise", foreign_keys="Comment.user_id")
    removed_by: Mapped[User | None] = relationship(
        lazy="raise", foreign_keys="Comment.removed_by_id"
    )

    __table_args__ = (
        # target of the parent foreign key below; Postgres requires a unique constraint on
        # exactly the referenced columns, though id alone is already unique
        UniqueConstraint("post_id", "id"),
        # a parent must be on the same post; MATCH SIMPLE skips the check when parent_id is NULL
        ForeignKeyConstraint(
            ["post_id", "parent_id"], ["comments.post_id", "comments.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(sql_text("length(trim(text)) > 0"), name="text_not_blank"),
        CheckConstraint(
            sql_text("(removed_at IS NULL) = (removed_by_id IS NULL)"),
            name="removed_by_with_removed_at",
        ),
        CheckConstraint(
            sql_text("removal_reason IS NULL OR removed_at IS NOT NULL"),
            name="removal_reason_needs_removal",
        ),
        CheckConstraint(
            sql_text("lock_reason IS NULL OR locked_at IS NOT NULL"), name="lock_reason_needs_lock"
        ),
        CheckConstraint(
            sql_text("text IS NOT NULL OR deleted_at IS NOT NULL"), name="content_until_deleted"
        ),
        CheckConstraint(
            sql_text("NOT admin_deleted OR deleted_at IS NOT NULL"),
            name="admin_deleted_needs_deleted",
        ),
        CheckConstraint(sql_text(f"length(text) <= {TEXT_MAX_LENGTH}"), name="text_length"),
        CheckConstraint(sql_text(f"cardinality(tags) <= {TAGS_MAX_COUNT}"), name="tags_count"),
        Index("ix_comments_tags", "tags", postgresql_using="gin"),
    )

    def visible_to(self, viewer: Viewer | None) -> bool:
        """
        Return whether `viewer` may see the comment's content.

        Purged: nobody. Deleted: admins only. Removed: the author, holders of
        `Grant.COMMENT_REMOVE`, and admins. Otherwise everyone.
        """
        if self.text is None:
            return False
        if self.deleted_at is not None:
            return viewer is not None and viewer.is_admin
        if self.removed_at is not None:
            return viewer is not None and (
                viewer.id == self.user_id or viewer.may(Grant.COMMENT_REMOVE)
            )
        return True

    @property
    def markdown_id_prefix(self) -> str:
        """Prefix for element ids in the rendered text, unique per comment."""
        return f"comment-{self.slug}"


# defined after the class: the mixin columns only exist on the mapped class
Index("ix_comments_post_id_created_at_id", Comment.post_id, Comment.created_at, Comment.id)
