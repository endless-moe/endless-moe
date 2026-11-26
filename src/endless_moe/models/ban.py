import unicodedata
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import REASON_MAX_LENGTH, Base, IdMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.user import User

# the moderator's message, sent only in the conversation a ban starts
BAN_MESSAGE_MAX_LENGTH = 10_000
_MESSAGE_CONTROLS = frozenset("\n\t")


def validate_ban_message(value: str) -> str | None:
    """
    Return `value` with line breaks normalized to `\n` and stripped, or `None` if that leaves
    it empty.

    Raises `ValueError` if it's longer than `BAN_MESSAGE_MAX_LENGTH` or holds a control
    character other than a tab or line break.
    """
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(value) > BAN_MESSAGE_MAX_LENGTH:
        raise ValueError(f"Messages may be at most {BAN_MESSAGE_MAX_LENGTH} characters.")
    if any(unicodedata.category(c) == "Cc" and c not in _MESSAGE_CONTROLS for c in value):
        raise ValueError(
            "Messages can't contain control characters other than tabs and line breaks."
        )
    return value or None


class Ban(IdMixin, Base):
    """
    One ban of a user by a holder of `Grant.USER_BAN`. Rows are kept as history.

    A ban is active while `lifted_at` is NULL and `expires_at` is NULL or later than now.
    Unbanning sets `lifted_at`; so does the next ban, for the row it replaces, including an
    expired one. At most one row per user has `lifted_at` NULL.
    """

    __tablename__ = "bans"

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    banned_by_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # NULL is permanent
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # internal; shown only to holders of `Grant.USER_BAN`
    reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH))
    # Markdown; sent to the banned user in the conversation the ban starts
    message: Mapped[str | None] = mapped_column(String(BAN_MESSAGE_MAX_LENGTH))
    # the item the ban was issued from; a comment ban stores its post too
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))
    lifted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lifted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))

    user: Mapped[User] = relationship(lazy="raise", foreign_keys=[user_id])
    banned_by: Mapped[User] = relationship(lazy="raise", foreign_keys=[banned_by_id])
    lifted_by: Mapped[User | None] = relationship(lazy="raise", foreign_keys=[lifted_by_id])
    post: Mapped[Post | None] = relationship(lazy="raise", foreign_keys=[post_id])
    comment: Mapped[Comment | None] = relationship(lazy="raise", foreign_keys=[comment_id])

    __table_args__ = (
        Index(
            "uq_bans_user_id_unlifted",
            "user_id",
            unique=True,
            postgresql_where=text("lifted_at IS NULL"),
        ),
    )

    def active_at(self, now: datetime) -> bool:
        """Return whether the ban is in force at `now`: not lifted and not expired."""
        return self.lifted_at is None and (self.expires_at is None or self.expires_at > now)
