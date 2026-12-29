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
    """A team conversation's state. It's the same for every mod."""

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
    """How a mod sent a message in a team conversation."""

    # shown to the user as from the team, without the mod's name
    TEAM = "team"
    # shown to the user as from the team, with the mod's name
    TEAM_NAMED = "team_named"
    # only shown to mods
    PRIVATE_NOTE = "private_note"


# the kinds the user sees
PUBLIC_TEAM_KINDS: frozenset[TeamKind] = frozenset({TeamKind.TEAM, TeamKind.TEAM_NAMED})


def validate_subject(value: str) -> None:
    """Check a subject that's already trimmed."""
    if not value.strip():
        raise ValueError("Subjects can't be blank.")
    if len(value) > SUBJECT_MAX_LENGTH:
        raise ValueError(f"Subjects may not exceed {SUBJECT_MAX_LENGTH} characters.")
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Subjects can't contain line breaks or control characters.")


class Conversation(IdMixin, SlugMixin, Base):
    """
    A conversation between two users or between a user and the mod team.

    A team conversation has one participant row for the user and an `is_team` row for each mod who
    opened it.
    """

    __tablename__ = "conversations"

    # 32^8 is about 1 trillion. a collision only makes that one slug longer
    slug_length = 8

    # plain text. NULL only after being purged
    subject: Mapped[str | None] = mapped_column(String(SUBJECT_MAX_LENGTH))
    creator_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # when the newest message was sent, even if it was deleted since. private notes don't count
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # set when the user who started it deletes their account and messages. the purge then erases
    # `subject`. not set if they started it as a mod
    subject_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # a `TeamState` value. NULL for a conversation between two users
    team_state: Mapped[str | None] = mapped_column(String)
    # the report a mod answered by starting this conversation with its reporter
    report_id: Mapped[int | None] = mapped_column(
        ForeignKey("reports.id", ondelete="RESTRICT"), index=True
    )
    # the ban that started this conversation
    ban_id: Mapped[int | None] = mapped_column(ForeignKey("bans.id", ondelete="RESTRICT"))
    # the post or comment that its author appealed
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
        Index(
            "uq_conversations_ban_id",
            "ban_id",
            unique=True,
            postgresql_where=sql_text("ban_id IS NOT NULL"),
        ),
        # an item can only be appealed once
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
    A user in a conversation and when they last read it.

    `is_team` rows are for mods who opened a team conversation. It doesn't show up in their own
    messages.
    """

    __tablename__ = "conversation_participants"

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # NULL if they haven't opened it yet
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_team: Mapped[bool] = mapped_column(server_default=false())

    # async sessions can't lazy-load. "raise" makes a missing eager load fail at the access
    user: Mapped[User] = relationship(lazy="raise")

    # a mod who wrote to the team as a user has a row on each side
    __table_args__ = (UniqueConstraint("conversation_id", "user_id", "is_team"),)


class Message(IdMixin, SlugMixin, SoftDeleteMixin, Base):
    __tablename__ = "messages"

    slug_length = 8

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="RESTRICT")
    )
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    # Markdown source. NULL only after being purged
    text: Mapped[str | None] = mapped_column(Text)
    # `text` rendered when sent
    text_html: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # a `TeamKind` value if a mod sent it for the team. NULL if the author sent it as themselves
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
        """Prefix that keeps element ids in the rendered text unique on the page."""
        return f"message-{self.slug}"
