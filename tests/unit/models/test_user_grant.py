import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, UserGrant
from endless_moe.models.user_grant import GRANT_LABELS, Grant, role_label


def _user_grants() -> Table:
    return Base.metadata.tables["user_grants"]


def test_grant_values() -> None:
    assert [grant.value for grant in Grant] == [
        "all",
        "post.edit_tags",
        "post.edit_title",
        "post.remove",
        "comment.remove",
        "post.lock",
        "comment.lock",
        "user.mod_notes",
        "modmail",
        "reports",
        "report.reasons",
        "user.ban",
        "distinguish",
        "post.restricted",
        "post.move",
        "tags.manage",
    ]


def test_grant_labels_in_form_order() -> None:
    assert list(GRANT_LABELS.items()) == [
        (Grant.ALL, "Everything"),
        (Grant.EDIT_TAGS, "Edit tags"),
        (Grant.EDIT_TITLE, "Edit title"),
        (Grant.POST_REMOVE, "Remove posts"),
        (Grant.COMMENT_REMOVE, "Remove comments"),
        (Grant.POST_LOCK, "Lock posts"),
        (Grant.COMMENT_LOCK, "Lock comments"),
        (Grant.USER_MOD_NOTES, "Mod notes"),
        (Grant.MODMAIL, "Modmail"),
        (Grant.REPORTS, "Reports"),
        (Grant.REPORT_REASONS, "Edit report reasons"),
        (Grant.USER_BAN, "Ban users"),
        (Grant.DISTINGUISH, "Distinguish"),
        (Grant.POST_RESTRICTED, "Post in restricted groups"),
        (Grant.POST_MOVE, "Move posts"),
        (Grant.TAGS_MANAGE, "Edit the tag list"),
    ]


def test_table_name() -> None:
    assert UserGrant.__tablename__ == "user_grants"


def test_columns() -> None:
    columns = _user_grants().c
    assert set(columns.keys()) == {
        "id",
        "user_id",
        "grant",
        "group_id",
        "granted_by_id",
        "created_at",
    }
    assert not columns.user_id.nullable
    assert not columns.grant.nullable
    assert columns.group_id.nullable
    assert not columns.granted_by_id.nullable
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_user_grants()).compile(dialect=dialect))
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _user_grants().foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "user_id": "users.id",
        "group_id": "groups.id",
        "granted_by_id": "users.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_unique_sitewide_index() -> None:
    (index,) = _user_grants().indexes
    assert index.name == "uq_user_grants_user_id_grant_sitewide"
    assert index.unique
    assert [column.name for column in index.columns] == ["user_id", "grant"]
    assert str(index.dialect_options["postgresql"]["where"]) == "group_id IS NULL"


@pytest.mark.parametrize(
    ("is_admin", "grants", "label"),
    [
        (True, frozenset(), "Admin"),
        (True, frozenset({"all"}), "Admin"),
        (False, frozenset({"all"}), "Moderator"),
        (False, frozenset({"post.edit_tags"}), "Trusted user"),
        (False, frozenset(), None),
    ],
)
def test_role_label(is_admin: bool, grants: frozenset[str], label: str | None) -> None:
    assert role_label(is_admin=is_admin, grants=grants) == label
