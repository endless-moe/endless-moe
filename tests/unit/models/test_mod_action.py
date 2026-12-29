import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, ModActionEntry
from endless_moe.models.base import REASON_MAX_LENGTH
from endless_moe.models.mod_action import (
    MOD_LOG_GRANT,
    ModAction,
    may_view_mod_log,
    validate_reason,
)
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.user_grant import Grant
from tests.unit.builders import make_viewer


def _mod_actions() -> Table:
    return Base.metadata.tables["mod_actions"]


def test_action_values() -> None:
    assert [action.value for action in ModAction] == [
        "post_tags_edited",
        "post_title_edited",
        "grant_added",
        "grant_removed",
        "log_redacted",
        "post_removed",
        "post_unremoved",
        "post_locked",
        "post_unlocked",
        "comment_removed",
        "comment_unremoved",
        "comment_locked",
        "comment_unlocked",
        "post_deleted",
        "comment_deleted",
        "mod_note_added",
        "mod_note_deleted",
        "reports_approved",
        "report_reason_added",
        "report_reason_edited",
        "report_reason_retired",
        "report_reason_restored",
        "user_banned",
        "user_unbanned",
        "post_distinguished",
        "post_undistinguished",
        "comment_distinguished",
        "comment_undistinguished",
        "post_moved",
        "tag_added",
        "tag_edited",
        "tag_retired",
        "tag_restored",
    ]


def test_mod_log_grant() -> None:
    assert MOD_LOG_GRANT == {
        ModAction.POST_TAGS_EDITED: Grant.EDIT_TAGS,
        ModAction.POST_TITLE_EDITED: Grant.EDIT_TITLE,
        ModAction.GRANT_ADDED: Grant.ALL,
        ModAction.GRANT_REMOVED: Grant.ALL,
        ModAction.LOG_REDACTED: Grant.ALL,
        ModAction.POST_REMOVED: Grant.POST_REMOVE,
        ModAction.POST_UNREMOVED: Grant.POST_REMOVE,
        ModAction.POST_LOCKED: Grant.POST_LOCK,
        ModAction.POST_UNLOCKED: Grant.POST_LOCK,
        ModAction.COMMENT_REMOVED: Grant.COMMENT_REMOVE,
        ModAction.COMMENT_UNREMOVED: Grant.COMMENT_REMOVE,
        ModAction.COMMENT_LOCKED: Grant.COMMENT_LOCK,
        ModAction.COMMENT_UNLOCKED: Grant.COMMENT_LOCK,
        ModAction.POST_DELETED: Grant.ALL,
        ModAction.COMMENT_DELETED: Grant.ALL,
        ModAction.MOD_NOTE_ADDED: Grant.USER_MOD_NOTES,
        ModAction.MOD_NOTE_DELETED: Grant.USER_MOD_NOTES,
        ModAction.REPORTS_APPROVED: Grant.REPORTS,
        ModAction.REPORT_REASON_ADDED: Grant.REPORT_REASONS,
        ModAction.REPORT_REASON_EDITED: Grant.REPORT_REASONS,
        ModAction.REPORT_REASON_RETIRED: Grant.REPORT_REASONS,
        ModAction.REPORT_REASON_RESTORED: Grant.REPORT_REASONS,
        ModAction.USER_BANNED: Grant.USER_BAN,
        ModAction.USER_UNBANNED: Grant.USER_BAN,
        ModAction.POST_DISTINGUISHED: Grant.DISTINGUISH,
        ModAction.POST_UNDISTINGUISHED: Grant.DISTINGUISH,
        ModAction.COMMENT_DISTINGUISHED: Grant.DISTINGUISH,
        ModAction.COMMENT_UNDISTINGUISHED: Grant.DISTINGUISH,
        ModAction.POST_MOVED: Grant.POST_MOVE,
        ModAction.TAG_ADDED: Grant.TAGS_MANAGE,
        ModAction.TAG_EDITED: Grant.TAGS_MANAGE,
        ModAction.TAG_RETIRED: Grant.TAGS_MANAGE,
        ModAction.TAG_RESTORED: Grant.TAGS_MANAGE,
    }
    assert set(MOD_LOG_GRANT) == set(ModAction)


def test_note_actions_stay_out_of_post_log() -> None:
    post_log_values = {action.value for action in PostLogAction}
    assert ModAction.MOD_NOTE_ADDED.value not in post_log_values
    assert ModAction.MOD_NOTE_DELETED.value not in post_log_values


@pytest.mark.parametrize(
    "action",
    [
        ModAction.REPORTS_APPROVED,
        ModAction.REPORT_REASON_ADDED,
        ModAction.REPORT_REASON_EDITED,
        ModAction.REPORT_REASON_RETIRED,
        ModAction.REPORT_REASON_RESTORED,
    ],
)
def test_report_actions_stay_out_of_post_log(action: ModAction) -> None:
    assert action.value not in {post_log_action.value for post_log_action in PostLogAction}


@pytest.mark.parametrize("action", [ModAction.USER_BANNED, ModAction.USER_UNBANNED])
def test_ban_actions_stay_out_of_post_log(action: ModAction) -> None:
    assert action.value not in {post_log_action.value for post_log_action in PostLogAction}


@pytest.mark.parametrize(
    ("value", "expected"),
    [("  x  ", "x"), ("", None), ("  ", None), ("a" * 500, "a" * 500)],
)
def test_validate_reason(value: str, expected: str | None) -> None:
    assert validate_reason(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("a" * 501, "Reasons may be at most 500 characters."),
        ("a\nb", "Reasons can't contain line breaks or control characters."),
        ("a\x00b", "Reasons can't contain line breaks or control characters."),
    ],
)
def test_validate_reason_rejects(value: str, message: str) -> None:
    with pytest.raises(ValueError) as raised:
        validate_reason(value)

    assert str(raised.value) == message


def test_table_name_and_slug_length() -> None:
    assert ModActionEntry.__tablename__ == "mod_actions"
    assert ModActionEntry.slug_length == 6
    assert REASON_MAX_LENGTH == 500


def test_columns() -> None:
    columns = _mod_actions().c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "created_at",
        "action",
        "actor_id",
        "post_id",
        "target_user_id",
        "comment_id",
        "post_log_entry_id",
        "reason",
        "details",
    }
    for name in ("slug", "action", "actor_id", "details"):
        assert not columns[name].nullable
    for name in ("post_id", "target_user_id", "comment_id", "post_log_entry_id", "reason"):
        assert columns[name].nullable
    assert columns.reason.type.length == REASON_MAX_LENGTH  # type: ignore[attr-defined]
    assert columns.slug.unique


def test_defaults() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_mod_actions()).compile(dialect=dialect))
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "details JSONB DEFAULT '{}' NOT NULL" in ddl


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _mod_actions().foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "actor_id": "users.id",
        "post_id": "posts.id",
        "target_user_id": "users.id",
        "comment_id": "comments.id",
        "post_log_entry_id": "post_log_entries.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_relationships_never_lazy_load() -> None:
    relationships = ModActionEntry.__mapper__.relationships
    assert set(relationships.keys()) == {
        "actor",
        "post",
        "target_user",
        "comment",
        "post_log_entry",
    }
    for relationship in relationships:
        assert relationship.lazy == "raise"
    local = {name: [c.name for c in r.local_columns] for name, r in relationships.items()}
    assert local == {
        "actor": ["actor_id"],
        "post": ["post_id"],
        "target_user": ["target_user_id"],
        "comment": ["comment_id"],
        "post_log_entry": ["post_log_entry_id"],
    }


def test_indexes() -> None:
    indexes = {i.name: [c.name for c in i.columns] for i in _mod_actions().indexes}
    assert indexes == {
        "ix_mod_actions_slug": ["slug"],
        "ix_mod_actions_created_at": ["created_at"],
        "ix_mod_actions_comment_id_created_at": ["comment_id", "created_at"],
    }


@pytest.mark.parametrize(
    ("is_admin", "grants", "banned", "expected"),
    [
        (True, (), False, True),
        (False, (Grant.ALL,), False, True),
        (False, (Grant.EDIT_TAGS,), False, True),
        (False, (Grant.REPORTS,), False, True),
        (False, (Grant.MODMAIL,), False, False),
        (False, (Grant.ALL,), True, False),
        (False, (), False, False),
    ],
)
def test_may_view_mod_log(
    is_admin: bool, grants: tuple[Grant, ...], banned: bool, expected: bool
) -> None:
    viewer = make_viewer(*grants, is_admin=is_admin, banned=banned)

    assert may_view_mod_log(viewer) is expected
