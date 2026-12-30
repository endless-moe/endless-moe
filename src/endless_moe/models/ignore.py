from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base


class PostIgnore(Base):
    """An ignored post. Only the user who ignored it can see that."""

    __tablename__ = "post_ignores"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="RESTRICT"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_post_ignores_user_id_created_at", "user_id", "created_at"),)


class ListingIgnore(Base):
    """
    A tag or link domain whose posts a user ignores in listings. Only that user can see it.

    It also covers sub-tags or subdomains.
    """

    __tablename__ = "listing_ignores"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    # a `FilterKind` value. no CHECK so adding one doesn't need a migration
    kind: Mapped[str] = mapped_column(String, primary_key=True)
    # normalized like `ListingFilter.value`
    value: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
