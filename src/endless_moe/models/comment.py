from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import (
    Base,
    EditableMixin,
    IdMixin,
    SlugMixin,
    SoftDeleteMixin,
    TimestampMixin,
)
from endless_moe.models.post import TEXT_MAX_LENGTH, Post
from endless_moe.models.tags import TAGS_MAX_COUNT
from endless_moe.models.user import User


class Comment(IdMixin, SlugMixin, TimestampMixin, SoftDeleteMixin, EditableMixin, Base):
    __tablename__ = "comments"

    # 32^6 is about 1 billion; a collision only lengthens that one slug
    slug_length = 6

    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # NULL for a top-level comment
    parent_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    # Markdown source; NULL only after being purged
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when submitted; NULL renders live on view
    text_html: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))

    # async sessions can't lazy-load; "raise" makes a missing eager load fail at the access
    post: Mapped[Post] = relationship(lazy="raise")
    user: Mapped[User] = relationship(lazy="raise")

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
            sql_text("text IS NOT NULL OR deleted_at IS NOT NULL"), name="content_until_deleted"
        ),
        CheckConstraint(sql_text(f"length(text) <= {TEXT_MAX_LENGTH}"), name="text_length"),
        CheckConstraint(sql_text(f"cardinality(tags) <= {TAGS_MAX_COUNT}"), name="tags_count"),
        Index("ix_comments_tags", "tags", postgresql_using="gin"),
    )

    @property
    def markdown_id_prefix(self) -> str:
        """Prefix for element ids in the rendered text, unique per comment."""
        return f"comment-{self.slug}"


# defined after the class: the mixin columns only exist on the mapped class
Index("ix_comments_post_id_created_at_id", Comment.post_id, Comment.created_at, Comment.id)
