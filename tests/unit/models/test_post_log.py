from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, PostLogEntry
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post_log import (
    AUTHOR_NAMED_POST_LOG_ACTIONS,
    COMMENT_DISTINGUISH_LOG_ACTIONS,
    NAMED_POST_LOG_ACTIONS,
    REDACTABLE_POST_LOG_ACTIONS,
    PostLogAction,
)


def _post_log_entries() -> Table:
    return Base.metadata.tables["post_log_entries"]


def test_action_values() -> None:
    assert [action.value for action in PostLogAction] == [
        "post_tags_edited",
        "post_title_edited",
        "post_removed",
        "post_unremoved",
        "post_locked",
        "post_unlocked",
        "post_distinguished",
        "post_undistinguished",
        "comment_distinguished",
        "comment_undistinguished",
        "post_moved",
    ]


def test_redactable_actions() -> None:
    assert {
        PostLogAction.POST_TAGS_EDITED,
        PostLogAction.POST_TITLE_EDITED,
    } == REDACTABLE_POST_LOG_ACTIONS


def test_named_actions() -> None:
    assert {
        PostLogAction.POST_TAGS_EDITED,
        PostLogAction.POST_TITLE_EDITED,
    } == NAMED_POST_LOG_ACTIONS


def test_author_named_actions() -> None:
    assert {
        PostLogAction.POST_DISTINGUISHED,
        PostLogAction.POST_UNDISTINGUISHED,
        PostLogAction.POST_MOVED,
    } == AUTHOR_NAMED_POST_LOG_ACTIONS
    assert {
        PostLogAction.COMMENT_DISTINGUISHED,
        PostLogAction.COMMENT_UNDISTINGUISHED,
    } == COMMENT_DISTINGUISH_LOG_ACTIONS


def test_actions_share_mod_action_strings() -> None:
    # the post log looks up an action's grant through MOD_LOG_GRANT by this string
    assert {action.value for action in PostLogAction} <= {action.value for action in ModAction}


def test_table_name_and_slug_length() -> None:
    assert PostLogEntry.__tablename__ == "post_log_entries"
    assert PostLogEntry.slug_length == 6


def test_columns() -> None:
    columns = _post_log_entries().c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "created_at",
        "post_id",
        "actor_id",
        "comment_id",
        "action",
        "details",
        "redacted_at",
        "redacted_by_id",
    }
    for name in ("slug", "post_id", "actor_id", "action", "details"):
        assert not columns[name].nullable
    for name in ("comment_id", "redacted_at", "redacted_by_id"):
        assert columns[name].nullable
    assert columns.slug.unique


def test_defaults() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_post_log_entries()).compile(dialect=dialect))
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "details JSONB DEFAULT '{}' NOT NULL" in ddl
    assert "redacted_at TIMESTAMP WITH TIME ZONE," in ddl


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _post_log_entries().foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "post_id": "posts.id",
        "actor_id": "users.id",
        "comment_id": "comments.id",
        "redacted_by_id": "users.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_relationships_never_lazy_load() -> None:
    relationships = PostLogEntry.__mapper__.relationships
    assert set(relationships.keys()) == {"actor", "post", "comment"}
    for relationship in relationships:
        assert relationship.lazy == "raise"
    assert [c.name for c in relationships["actor"].local_columns] == ["actor_id"]
    assert [c.name for c in relationships["post"].local_columns] == ["post_id"]
    assert [c.name for c in relationships["comment"].local_columns] == ["comment_id"]


def test_indexes() -> None:
    indexes = {i.name: [c.name for c in i.columns] for i in _post_log_entries().indexes}
    assert indexes == {
        "ix_post_log_entries_slug": ["slug"],
        "ix_post_log_entries_post_id_created_at": ["post_id", "created_at"],
    }
