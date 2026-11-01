from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, LargeBinary, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base

RESERVED_REASON_DELETED = "deleted_account"
RESERVED_REASON_RESERVED = "reserved"


class ReservedUsername(Base):
    """
    A username no one may register: a deleted account's, or one reserved by an admin.

    Stored as `lib.usernames.username_hash`, so the table doesn't list who left.
    """

    __tablename__ = "reserved_usernames"

    name_hash: Mapped[bytes] = mapped_column(LargeBinary(32), primary_key=True)
    reason: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            text(f"reason IN ('{RESERVED_REASON_DELETED}', '{RESERVED_REASON_RESERVED}')"),
            name="reason_known",
        ),
        CheckConstraint(text("octet_length(name_hash) = 32"), name="name_hash_length"),
    )
