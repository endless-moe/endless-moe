from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, ClassVar

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, MetaData, String, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# set before the first migration; changing it later means renaming every constraint
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# moderator reasons: removal, lock, and every `mod_actions` row
REASON_MAX_LENGTH = 500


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

    The row stays; the purge nulls its content columns once the purge retention has passed.
    """

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RemovableMixin:
    """
    Moderator removal. `removed_at` and `removed_by_id` are set together; `removal_reason`
    only with them. Un-removal clears all three. The purge clears `removal_reason`.
    """

    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # shown to the author in the removal notice; the log's copy is on the `mod_actions` row
    removal_reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH))


class EditableMixin:
    """
    Author editing. `edited_at` is when the text last changed after the edit grace period.

    Needs `TimestampMixin`'s `created_at`.
    """

    if TYPE_CHECKING:
        # declared by TimestampMixin; an annotation here at runtime would map a second column
        created_at: datetime

    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def in_edit_grace(self, now: datetime, grace: timedelta) -> bool:
        """Return whether `now` is less than `grace` after creation."""
        return now - self.created_at < grace
