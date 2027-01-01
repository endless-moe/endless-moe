from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base


class PostVote(Base):
    """A vote on a post. Who voted is never shown. Deleted after voting on the post closes."""

    __tablename__ = "post_votes"

    # first in the key so that the key's index can count a post's votes
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_post_votes_user_id_created_at", "user_id", "created_at"),)


class CommentVote(Base):
    """A vote on a comment. Who voted is never shown. Deleted after voting on the comment closes."""

    __tablename__ = "comment_votes"

    # first in the key so that the key's index can count a comment's votes
    comment_id: Mapped[int] = mapped_column(
        ForeignKey("comments.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_comment_votes_user_id_created_at", "user_id", "created_at"),)
