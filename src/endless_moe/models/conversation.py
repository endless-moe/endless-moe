import unicodedata
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import Base, IdMixin, SlugMixin, SoftDeleteMixin
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.user import User

SUBJECT_MAX_LENGTH = 200


def validate_subject(value: str) -> None:
    """Raise `ValueError` if `value` is not a legal subject. Checks only; trim before calling."""
    if not value.strip():
        raise ValueError("Subjects can't be blank.")
    if len(value) > SUBJECT_MAX_LENGTH:
        raise ValueError(f"Subjects may not exceed {SUBJECT_MAX_LENGTH} characters.")
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Subjects can't contain line breaks or control characters.")


class Conversation(IdMixin, SlugMixin, Base):
    """
    A private conversation with a subject; its participants and messages are separate rows.

    Account deletion with "Delete them all" sets `subject_deleted_at` on the conversations
    the user started; the purge then empties `subject`.
    """

    __tablename__ = "conversations"

    # 32^8 is about 1 trillion; a collision only lengthens that one slug
    slug_length = 8

    # plain text; NULL only after being purged
    subject: Mapped[str | None] = mapped_column(String(SUBJECT_MAX_LENGTH))
    creator_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # the newest message's creation time; deleting a message leaves it
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    subject_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            sql_text("subject IS NOT NULL OR subject_deleted_at IS NOT NULL"),
            name="subject_until_deleted",
        ),
    )


class ConversationParticipant(IdMixin, Base):
    """One side of a conversation, holding that side's read state."""

    __tablename__ = "conversation_participants"

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # when this participant last opened the conversation; NULL until then
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # async sessions can't lazy-load; "raise" makes a missing eager load fail at the access
    user: Mapped[User] = relationship(lazy="raise")

    __table_args__ = (UniqueConstraint("conversation_id", "user_id"),)


class Message(IdMixin, SlugMixin, SoftDeleteMixin, Base):
    __tablename__ = "messages"

    slug_length = 8

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT")
    )
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # Markdown source; NULL only after being purged
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when sent
    text_html: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    author: Mapped[User] = relationship(lazy="raise")

    __table_args__ = (
        CheckConstraint(sql_text("length(trim(text)) > 0"), name="text_not_blank"),
        CheckConstraint(
            sql_text("text IS NOT NULL OR deleted_at IS NOT NULL"), name="content_until_deleted"
        ),
        CheckConstraint(sql_text(f"length(text) <= {TEXT_MAX_LENGTH}"), name="text_length"),
        Index("ix_messages_conversation_id_created_at_id", "conversation_id", "created_at", "id"),
    )

    @property
    def markdown_id_prefix(self) -> str:
        """Prefix for element ids in the rendered text, unique per message."""
        return f"message-{self.slug}"
