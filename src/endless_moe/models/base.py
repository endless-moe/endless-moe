from datetime import datetime, timedelta
from typing import Any, ClassVar

from sqlalchemy import BigInteger, DateTime, Identity, MetaData, String, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# set before the first migration; changing it later means renaming every constraint
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


# how long deleted posts and comments stay visible to admins before the purge erases them
DELETED_RETENTION = timedelta(days=30)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class IdMixin:
    """Private bigint primary key, never exposed externally; see `SlugMixin`."""

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)


class SlugMixin:
    """
    Random public identifier, used in URLs in place of `id`.

    Subclasses must set `slug_length`, the starting length for new slugs. The column has
    no default, so a row inserted without a slug fails on NOT NULL. Unbounded so slugs
    can grow past `slug_length` on collision.
    """

    slug_length: ClassVar[int]

    slug: Mapped[str] = mapped_column(String, unique=True, index=True)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not hasattr(cls, "slug_length"):
            raise TypeError(f"{cls.__name__} uses SlugMixin but does not set slug_length")


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # onupdate only fires for ORM flushes; bulk update() and raw SQL leave this stale
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SoftDeleteMixin:
    """
    Author deletion. `deleted_at` is set once and never cleared.

    The row stays; the purge nulls its content columns once `purge_at` has passed.
    """

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def purge_at(self) -> datetime | None:
        """When the purge erases the content; `None` when not deleted."""
        if self.deleted_at is None:
            return None
        return self.deleted_at + DELETED_RETENTION
