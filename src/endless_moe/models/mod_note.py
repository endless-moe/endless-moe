import unicodedata
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import Base, IdMixin, SlugMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.user import User

MOD_NOTE_TEXT_MAX_LENGTH = 1000


class ModNoteType(StrEnum):
    GENERAL = "general"
    HELPFUL_USER = "helpful_user"
    SOLID_CONTRIBUTOR = "solid_contributor"
    SPAM_WATCH = "spam_watch"
    SPAM_WARNING = "spam_warning"
    ABUSE_WARNING = "abuse_warning"
    BAN = "ban"
    PERMABAN = "permaban"


# in display order; "Ban" and "Permaban" are labels only and change nothing about the account
MOD_NOTE_LABELS: dict[ModNoteType, str] = {
    ModNoteType.GENERAL: "General",
    ModNoteType.HELPFUL_USER: "Helpful user",
    ModNoteType.SOLID_CONTRIBUTOR: "Solid contributor",
    ModNoteType.SPAM_WATCH: "Spam watch",
    ModNoteType.SPAM_WARNING: "Spam warning",
    ModNoteType.ABUSE_WARNING: "Abuse warning",
    ModNoteType.BAN: "Ban",
    ModNoteType.PERMABAN: "Permaban",
}


def validate_mod_note_text(value: str) -> str | None:
    """
    Return `value` stripped, or `None` if that leaves it empty.

    Raises `ValueError` if it's longer than `MOD_NOTE_TEXT_MAX_LENGTH` or holds a control character.
    """
    value = value.strip()
    if len(value) > MOD_NOTE_TEXT_MAX_LENGTH:
        raise ValueError(f"Notes may be at most {MOD_NOTE_TEXT_MAX_LENGTH} characters.")
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Notes can't contain line breaks or control characters.")
    return value or None


class ModNote(IdMixin, SlugMixin, Base):
    """
    A note about a user by a holder of `Grant.USER_MOD_NOTES`, shown only to holders.

    The purge deletes notes whose subject's account was deleted longer ago than the purge
    retention. Deleting a note deletes the row.
    """

    __tablename__ = "mod_notes"

    slug_length = 6

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # the subject
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # a `ModNoteType` value; no check constraint, so adding a type only needs enum update
    type: Mapped[str] = mapped_column(String)
    text: Mapped[str | None] = mapped_column(String(MOD_NOTE_TEXT_MAX_LENGTH))
    # the item the note was written from; a comment note stores its post too
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))

    subject: Mapped[User] = relationship(lazy="raise", foreign_keys=[user_id])
    author: Mapped[User] = relationship(lazy="raise", foreign_keys=[author_id])
    post: Mapped[Post | None] = relationship(lazy="raise", foreign_keys=[post_id])
    comment: Mapped[Comment | None] = relationship(lazy="raise", foreign_keys=[comment_id])

    __table_args__ = (Index("ix_mod_notes_user_id_created_at", "user_id", "created_at"),)
