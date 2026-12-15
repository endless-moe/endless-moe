from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base


class PostVisit(Base):
    """
    A user's last visit to a post's page; one row per user and post. `previous_visited_at` is
    the visit before it, `None` after the first.
    """

    __tablename__ = "post_visits"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="RESTRICT"), primary_key=True
    )
    visited_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    previous_visited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_post_visits_visited_at", "visited_at"),)
