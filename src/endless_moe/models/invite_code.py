from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.lib.invite_codes import INVITE_CODE_ALPHABET, INVITE_CODE_LENGTH
from endless_moe.models.base import Base, IdMixin


class InviteCode(IdMixin, Base):
    """A code that lets one person register. It expires after `Settings.invite_expiry_days`."""

    __tablename__ = "invite_codes"

    # without the dashes it's shown with
    code: Mapped[str] = mapped_column(String(INVITE_CODE_LENGTH), unique=True)
    # the creator
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # the user who registered with it
    used_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), unique=True
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # changing the alphabet or length needs a hand-written migration that recreates code_shape.
    # autogenerate and `alembic check` don't compare CHECK bodies
    __table_args__ = (
        CheckConstraint(
            text(rf"code ~ '\A[{INVITE_CODE_ALPHABET}]{{{INVITE_CODE_LENGTH}}}\Z'"),
            name="code_shape",
        ),
        CheckConstraint(text("(used_by_id IS NULL) = (used_at IS NULL)"), name="used_together"),
    )
