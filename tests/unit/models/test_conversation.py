import pytest
from sqlalchemy import Table, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, Conversation, ConversationParticipant, Message
from endless_moe.models.conversation import (
    PUBLIC_TEAM_KINDS,
    SUBJECT_MAX_LENGTH,
    TEAM_NAME,
    TeamKind,
    TeamState,
    validate_subject,
)
from endless_moe.models.post import TEXT_MAX_LENGTH


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


def _ddl(name: str) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return " ".join(str(CreateTable(_table(name)).compile(dialect=dialect)).split())


def _indexes(name: str) -> dict[str | None, list[str]]:
    return {i.name: [c.name for c in i.columns] for i in _table(name).indexes}


def _foreign_keys(name: str) -> dict[str, str]:
    keys = {fk.parent.name: fk for fk in _table(name).foreign_keys}
    for key in keys.values():
        assert key.ondelete == "RESTRICT"
    return {column: key.target_fullname for column, key in keys.items()}


def test_subject_max_length() -> None:
    assert SUBJECT_MAX_LENGTH == 200


@pytest.mark.parametrize("value", ["Hello", "a" * 200, "Re: the 12th — café"])
def test_validate_subject_accepts(value: str) -> None:
    validate_subject(value)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "Subjects can't be blank."),
        ("   ", "Subjects can't be blank."),
        ("a" * 201, "Subjects may not exceed 200 characters."),
        ("a\nb", "Subjects can't contain line breaks or control characters."),
        ("a\tb", "Subjects can't contain line breaks or control characters."),
        ("a\x00b", "Subjects can't contain line breaks or control characters."),
    ],
)
def test_validate_subject(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_subject(value)


def test_team_name() -> None:
    assert TEAM_NAME == "Moderation team"


def test_team_state_values() -> None:
    assert [state.value for state in TeamState] == ["new", "in_progress", "archived"]


def test_team_kind_values() -> None:
    assert [kind.value for kind in TeamKind] == ["team", "team_named", "private_note"]


def test_public_team_kinds() -> None:
    assert frozenset({TeamKind.TEAM, TeamKind.TEAM_NAMED}) == PUBLIC_TEAM_KINDS


def test_slug_lengths() -> None:
    assert Conversation.slug_length == 8
    assert Message.slug_length == 8


def test_conversation_columns() -> None:
    columns = _table("conversations").c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "subject",
        "creator_id",
        "created_at",
        "last_activity_at",
        "subject_deleted_at",
        "team_state",
        "report_id",
        "ban_id",
        "post_id",
        "comment_id",
    }
    for name in ("slug", "creator_id", "created_at", "last_activity_at"):
        assert not columns[name].nullable
    for name in (
        "subject",
        "subject_deleted_at",
        "team_state",
        "report_id",
        "ban_id",
        "post_id",
        "comment_id",
    ):
        assert columns[name].nullable
    assert columns.slug.unique


def test_conversation_ddl() -> None:
    ddl = _ddl("conversations")
    assert "subject VARCHAR(200)," in ddl
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "last_activity_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "subject_deleted_at TIMESTAMP WITH TIME ZONE," in ddl
    assert "team_state VARCHAR," in ddl
    assert (
        "CONSTRAINT ck_conversations_subject_until_deleted"
        " CHECK (subject IS NOT NULL OR subject_deleted_at IS NOT NULL)" in ddl
    )
    assert (
        "CONSTRAINT ck_conversations_one_reference"
        " CHECK (num_nonnulls(post_id, comment_id, ban_id, report_id) <= 1)" in ddl
    )


def test_conversation_foreign_keys_and_indexes() -> None:
    assert _foreign_keys("conversations") == {
        "creator_id": "users.id",
        "report_id": "reports.id",
        "ban_id": "bans.id",
        "post_id": "posts.id",
        "comment_id": "comments.id",
    }
    assert _indexes("conversations") == {
        "ix_conversations_slug": ["slug"],
        "ix_conversations_creator_id": ["creator_id"],
        "ix_conversations_report_id": ["report_id"],
        "ix_conversations_team_state_last_activity_at_id": [
            "team_state",
            "last_activity_at",
            "id",
        ],
        "uq_conversations_ban_id": ["ban_id"],
        "uq_conversations_post_id": ["post_id"],
        "uq_conversations_comment_id": ["comment_id"],
    }
    (team_index,) = (
        i
        for i in _table("conversations").indexes
        if i.name == "ix_conversations_team_state_last_activity_at_id"
    )
    assert not team_index.unique
    assert str(team_index.dialect_options["postgresql"]["where"]) == "team_state IS NOT NULL"
    (ban_index,) = (
        i for i in _table("conversations").indexes if i.name == "uq_conversations_ban_id"
    )
    assert ban_index.unique
    assert str(ban_index.dialect_options["postgresql"]["where"]) == "ban_id IS NOT NULL"
    for column in ("post_id", "comment_id"):
        (item_index,) = (
            i for i in _table("conversations").indexes if i.name == f"uq_conversations_{column}"
        )
        assert item_index.unique
        assert str(item_index.dialect_options["postgresql"]["where"]) == f"{column} IS NOT NULL"


def test_conversation_reference_relationships() -> None:
    for name in ("post", "comment"):
        relationship = Conversation.__mapper__.relationships[name]
        assert relationship.lazy == "raise"
        assert [c.name for c in relationship.local_columns] == [f"{name}_id"]


def test_participant_columns() -> None:
    columns = _table("conversation_participants").c
    assert set(columns.keys()) == {"id", "conversation_id", "user_id", "last_read_at", "is_team"}
    assert not columns.conversation_id.nullable
    assert not columns.user_id.nullable
    assert columns.last_read_at.nullable
    assert not columns.is_team.nullable
    ddl = _ddl("conversation_participants")
    assert "last_read_at TIMESTAMP WITH TIME ZONE," in ddl
    assert "is_team BOOLEAN DEFAULT false NOT NULL" in ddl


def test_participant_constraints_and_indexes() -> None:
    assert _foreign_keys("conversation_participants") == {
        "conversation_id": "conversations.id",
        "user_id": "users.id",
    }
    uniques = {
        c.name: [col.name for col in c.columns]
        for c in _table("conversation_participants").constraints
        if isinstance(c, UniqueConstraint)
    }
    assert uniques == {
        "uq_conversation_participants_conversation_id_user_id_is_team": [
            "conversation_id",
            "user_id",
            "is_team",
        ]
    }
    assert _indexes("conversation_participants") == {
        "ix_conversation_participants_user_id": ["user_id"]
    }


def test_participant_user_never_lazy_loads() -> None:
    relationships = ConversationParticipant.__mapper__.relationships
    assert set(relationships.keys()) == {"user"}
    assert relationships["user"].lazy == "raise"


def test_message_columns() -> None:
    columns = _table("messages").c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "conversation_id",
        "author_id",
        "text",
        "text_html",
        "created_at",
        "deleted_at",
        "team_kind",
    }
    for name in ("slug", "conversation_id", "author_id", "created_at"):
        assert not columns[name].nullable
    for name in ("text", "text_html", "deleted_at", "team_kind"):
        assert columns[name].nullable
    assert columns.slug.unique


def test_message_ddl() -> None:
    ddl = _ddl("messages")
    assert "text TEXT," in ddl
    assert "text_html TEXT," in ddl
    assert "team_kind VARCHAR," in ddl
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "CONSTRAINT ck_messages_text_not_blank CHECK (length(trim(text)) > 0)" in ddl
    assert (
        "CONSTRAINT ck_messages_content_until_deleted"
        " CHECK (text IS NOT NULL OR deleted_at IS NOT NULL)" in ddl
    )
    assert f"CONSTRAINT ck_messages_text_length CHECK (length(text) <= {TEXT_MAX_LENGTH})" in ddl


def test_message_foreign_keys_and_indexes() -> None:
    assert _foreign_keys("messages") == {
        "conversation_id": "conversations.id",
        "author_id": "users.id",
    }
    assert _indexes("messages") == {
        "ix_messages_slug": ["slug"],
        "ix_messages_author_id": ["author_id"],
        "ix_messages_conversation_id_created_at_id": ["conversation_id", "created_at", "id"],
    }


def test_message_author_never_lazy_loads() -> None:
    relationships = Message.__mapper__.relationships
    assert set(relationships.keys()) == {"author"}
    assert relationships["author"].lazy == "raise"
    assert [c.name for c in relationships["author"].local_columns] == ["author_id"]


def test_markdown_id_prefix() -> None:
    assert Message(slug="k3x9qa2b").markdown_id_prefix == "message-k3x9qa2b"
