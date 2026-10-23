from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.lib.invite_codes import INVITE_CODE_ALPHABET, INVITE_CODE_LENGTH
from endless_moe.models.base import Base, IdMixin


class InviteCode(IdMixin, Base):
    """
    A code that lets one person register.

    Live while unused and newer than `Settings.invite_expiry_days`. Rows change only once,
    at redemption, so there is no `updated_at`.
    """

    __tablename__ = "invite_codes"

    # stored form from lib.invite_codes
    code: Mapped[str] = mapped_column(String(INVITE_CODE_LENGTH), unique=True)
    # the creator
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # the user who registered with it; unique, so each user registers with at most one code
    used_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), unique=True
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Changing the alphabet or length needs a hand-written migration recreating code_shape;
    # autogenerate and `alembic check` don't compare CHECK bodies.
    __table_args__ = (
        CheckConstraint(
            text(rf"code ~ '\A[{INVITE_CODE_ALPHABET}]{{{INVITE_CODE_LENGTH}}}\Z'"),
            name="code_shape",
        ),
        CheckConstraint(text("(used_by_id IS NULL) = (used_at IS NULL)"), name="used_together"),
    )
