import unicodedata
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import Base, IdMixin, SlugMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.user import User

REASON_LABEL_MAX_LENGTH = 100
REASON_DESCRIPTION_MAX_LENGTH = 300
REPORT_TEXT_MAX_LENGTH = 500


class ReportOutcome(StrEnum):
    # a moderator removed the item, or an admin deleted it
    REMOVED = "removed"
    # a holder approved the item: it stays up
    APPROVED = "approved"
    # the author deleted the item or their account
    DELETED = "deleted"


def validate_report_text(value: str) -> str | None:
    """
    Return `value` stripped, or `None` if that leaves it empty.

    Raises `ValueError` if it's longer than `REPORT_TEXT_MAX_LENGTH` or holds a control character.
    """
    value = value.strip()
    if len(value) > REPORT_TEXT_MAX_LENGTH:
        raise ValueError(f"Details may be at most {REPORT_TEXT_MAX_LENGTH} characters.")
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Details can't contain line breaks or control characters.")
    return value or None


class ReportReason(IdMixin, SlugMixin, Base):
    """
    A reason offered in the report form, edited by holders of `Grant.REPORT_REASONS`.

    Retiring a reason hides it from the form; reports that chose it keep it. Rows are never
    deleted.
    """

    __tablename__ = "report_reasons"

    slug_length = 4

    label: Mapped[str] = mapped_column(String(REASON_LABEL_MAX_LENGTH))
    # shown under the label in the form
    description: Mapped[str | None] = mapped_column(String(REASON_DESCRIPTION_MAX_LENGTH))
    # the form's order, ascending
    position: Mapped[int]
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReportReasonChoice(Base):
    """One reason ticked on a report; a report with text only has none."""

    __tablename__ = "report_reason_choices"

    report_id: Mapped[int] = mapped_column(
        ForeignKey("reports.id", ondelete="RESTRICT"), primary_key=True
    )
    reason_id: Mapped[int] = mapped_column(
        ForeignKey("report_reasons.id", ondelete="RESTRICT"), primary_key=True
    )


class Report(IdMixin, SlugMixin, Base):
    """
    A user's report of a post or a comment, shown only to holders of `Grant.REPORTS`.

    Open while `closed_at` is NULL. Closing sets `closed_at` and `outcome` together, and
    `closed_by_id` unless the author's deletion closed it (`ReportOutcome.DELETED`). Rows are
    never deleted; the purge blanks `text` once the item is purged.
    """

    __tablename__ = "reports"

    slug_length = 8

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reporter_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))
    text: Mapped[str | None] = mapped_column(String(REPORT_TEXT_MAX_LENGTH))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # a `ReportOutcome` value; no check on the value, so adding one only needs enum update
    outcome: Mapped[str | None] = mapped_column(String)
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # set when a holder first replies to the reporter; holders other than admins see the
    # reporter's name from then on
    reporter_revealed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    reporter: Mapped[User] = relationship(lazy="raise", foreign_keys=[reporter_id])
    post: Mapped[Post | None] = relationship(lazy="raise", foreign_keys=[post_id])
    comment: Mapped[Comment | None] = relationship(lazy="raise", foreign_keys=[comment_id])
    reasons: Mapped[list[ReportReason]] = relationship(
        lazy="raise",
        secondary="report_reason_choices",
        order_by=ReportReason.position,
        viewonly=True,
    )

    __table_args__ = (
        CheckConstraint(
            sql_text("(post_id IS NULL) <> (comment_id IS NULL)"),
            name="one_item",
        ),
        CheckConstraint(
            sql_text("(closed_at IS NULL) = (outcome IS NULL)"),
            name="outcome_with_closed",
        ),
        Index(
            "uq_reports_open_reporter_post",
            "reporter_id",
            "post_id",
            unique=True,
            postgresql_where=sql_text("closed_at IS NULL"),
        ),
        Index(
            "uq_reports_open_reporter_comment",
            "reporter_id",
            "comment_id",
            unique=True,
            postgresql_where=sql_text("closed_at IS NULL"),
        ),
        Index(
            "ix_reports_open_post_id",
            "post_id",
            postgresql_where=sql_text("closed_at IS NULL AND post_id IS NOT NULL"),
        ),
        Index(
            "ix_reports_open_comment_id",
            "comment_id",
            postgresql_where=sql_text("closed_at IS NULL AND comment_id IS NOT NULL"),
        ),
    )
