from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, ClassVar

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, MetaData, String, false, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# changing this means renaming every existing constraint
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# for the reasons mods give for their actions
REASON_MAX_LENGTH = 500


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class IdMixin:
    """Internal id. Never show it to users. `SlugMixin` adds a public one."""

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)


class SlugMixin:
    """
    Random public identifier, used in URLs instead of `id`.

    `slug_length` is the length new slugs start at. They get longer after a collision so the column
    has no limit.
    """

    slug_length: ClassVar[int]

    slug: Mapped[str] = mapped_column(String, unique=True, index=True)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not hasattr(cls, "slug_length"):
            raise TypeError(f"{cls.__name__} uses SlugMixin but does not set slug_length")


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # only ORM flushes update this. bulk update() and raw SQL leave it stale
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SoftDeleteMixin:
    """
    Deletion that keeps the row. `deleted_at` is never cleared.

    The purge erases the content once it was deleted long enough ago.
    """

    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RemovableMixin:
    """
    Removal by a mod. Restoring the item clears all three columns.

    The purge erases `removal_reason`.
    """

    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # shown to the author. the mod log has its own copy
    removal_reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH))


class EditableMixin:
    """Editing by the author. Needs `TimestampMixin`."""

    if TYPE_CHECKING:
        # comes from TimestampMixin. annotating it at runtime would map a second column
        created_at: datetime

    # when the text last changed after the edit grace period
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def in_edit_grace(self, now: datetime, grace: timedelta) -> bool:
        return now - self.created_at < grace


class VotableMixin:
    """Votes by other users. Needs `TimestampMixin`."""

    if TYPE_CHECKING:
        # comes from TimestampMixin. annotating it at runtime would map a second column
        created_at: datetime

    # stays the same after voting closes
    vote_count: Mapped[int] = mapped_column(server_default="0")
    # set by the daily job, which also deletes the rows that say who voted
    voting_closed: Mapped[bool] = mapped_column(server_default=false())

    def voting_open(self, now: datetime, period: timedelta) -> bool:
        """Check whether the item is young enough to vote on and wasn't closed by the daily job."""
        # the age isn't enough. a longer period would reopen items whose voters were already
        # deleted, so people could vote on them twice
        return not self.voting_closed and now - self.created_at < period
