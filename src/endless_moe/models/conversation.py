import unicodedata
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.ban import Ban
from endless_moe.models.base import Base, IdMixin, SlugMixin, SoftDeleteMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import TEXT_MAX_LENGTH, Post
from endless_moe.models.report import Report
from endless_moe.models.user import User

SUBJECT_MAX_LENGTH = 200

# the other side of a team conversation, as users see it
TEAM_NAME = "Moderation team"


class TeamState(StrEnum):
    """A team conversation's state, shared by every holder of the modmail grant."""

    NEW = "new"
    IN_PROGRESS = "in_progress"
    ARCHIVED = "archived"


# in the team inbox's tab order
TEAM_STATE_LABELS: dict[TeamState, str] = {
    TeamState.NEW: "New",
    TeamState.IN_PROGRESS: "In progress",
    TeamState.ARCHIVED: "Archived",
}


class TeamKind(StrEnum):
    """How a holder sent a message in a team conversation."""

    # shown to the user as from the team, without the holder's name
    TEAM = "team"
    # shown to the user as from the team, with the holder's name
    TEAM_NAMED = "team_named"
    # shown to holders only
    PRIVATE_NOTE = "private_note"


# the kinds the user sees
PUBLIC_TEAM_KINDS: frozenset[TeamKind] = frozenset({TeamKind.TEAM, TeamKind.TEAM_NAMED})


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
    the user started, except those the user started for the moderation team; the purge then
    empties `subject`.

    A team conversation has a `team_state`, one user-side participant row, and one `is_team`
    participant row per holder who has opened it. It may carry one reference: a post, a
    comment, a ban, or a report.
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
    # a `TeamState` value; NULL for a conversation between two users
    team_state: Mapped[str | None] = mapped_column(String)
    # the report a holder answered by starting this team conversation with its reporter
    report_id: Mapped[int | None] = mapped_column(
        ForeignKey("reports.id", ondelete="RESTRICT"), index=True
    )
    # the ban that started this team conversation with the banned user
    ban_id: Mapped[int | None] = mapped_column(ForeignKey("bans.id", ondelete="RESTRICT"))
    # the post or comment its author appealed in this team conversation
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))

    post: Mapped[Post | None] = relationship(lazy="raise", foreign_keys=[post_id])
    comment: Mapped[Comment | None] = relationship(lazy="raise", foreign_keys=[comment_id])
    ban: Mapped[Ban | None] = relationship(lazy="raise", foreign_keys=[ban_id])
    report: Mapped[Report | None] = relationship(lazy="raise", foreign_keys=[report_id])

    __table_args__ = (
        CheckConstraint(
            sql_text("subject IS NOT NULL OR subject_deleted_at IS NOT NULL"),
            name="subject_until_deleted",
        ),
        CheckConstraint(
            sql_text("num_nonnulls(post_id, comment_id, ban_id, report_id) <= 1"),
            name="one_reference",
        ),
        Index(
            "ix_conversations_team_state_last_activity_at_id",
            "team_state",
            "last_activity_at",
            "id",
            postgresql_where=sql_text("team_state IS NOT NULL"),
        ),
        # one conversation per ban
        Index(
            "uq_conversations_ban_id",
            "ban_id",
            unique=True,
            postgresql_where=sql_text("ban_id IS NOT NULL"),
        ),
        # one appeal conversation per item; only its author can appeal
        Index(
            "uq_conversations_post_id",
            "post_id",
            unique=True,
            postgresql_where=sql_text("post_id IS NOT NULL"),
        ),
        Index(
            "uq_conversations_comment_id",
            "comment_id",
            unique=True,
            postgresql_where=sql_text("comment_id IS NOT NULL"),
        ),
    )


class ConversationParticipant(IdMixin, Base):
    """
    One side of a conversation, holding that side's read state.

    An `is_team` row holds one modmail holder's read state in a team conversation; it doesn't
    make the conversation one of that user's own.
    """

    __tablename__ = "conversation_participants"

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # when this participant last opened the conversation; NULL until then
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_team: Mapped[bool] = mapped_column(server_default=false())

    # async sessions can't lazy-load; "raise" makes a missing eager load fail at the access
    user: Mapped[User] = relationship(lazy="raise")

    # a holder who wrote to the team from their own account has a row on each side
    __table_args__ = (UniqueConstraint("conversation_id", "user_id", "is_team"),)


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
    # a `TeamKind` value for a message a holder sent for the team; NULL for one sent as oneself
    team_kind: Mapped[str | None] = mapped_column(String)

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
