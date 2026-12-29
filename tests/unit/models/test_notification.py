from sqlalchemy import CheckConstraint, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, Notification
from endless_moe.models.notification import NotificationKind


def _notifications() -> Table:
    return Base.metadata.tables["notifications"]


def test_kind_values() -> None:
    assert [kind.value for kind in NotificationKind] == ["comment_reply", "post_reply", "mention"]


def test_table_name_and_slug_length() -> None:
    assert Notification.__tablename__ == "notifications"
    assert Notification.slug_length == 8


def test_columns() -> None:
    columns = _notifications().c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "recipient_id",
        "kind",
        "comment_id",
        "post_id",
        "created_at",
        "read_at",
    }
    for name in ("slug", "recipient_id", "kind", "created_at"):
        assert not columns[name].nullable
    for name in ("comment_id", "post_id", "read_at"):
        assert columns[name].nullable
    assert columns.slug.unique


def test_column_types() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_notifications()).compile(dialect=dialect))
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "read_at TIMESTAMP WITH TIME ZONE," in ddl
    assert "kind VARCHAR NOT NULL" in ddl
    # only the item check. without one on kind, a new kind can be added without a migration
    assert ddl.count("CHECK") == 1


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _notifications().foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "recipient_id": "users.id",
        "comment_id": "comments.id",
        "post_id": "posts.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_one_item_check() -> None:
    checks = {
        c.name: str(c.sqltext)
        for c in _notifications().constraints
        if isinstance(c, CheckConstraint)
    }
    assert checks == {"ck_notifications_one_item": "(comment_id IS NULL) <> (post_id IS NULL)"}


def test_relationships_never_lazy_load() -> None:
    relationships = Notification.__mapper__.relationships
    assert set(relationships.keys()) == {"comment", "post"}
    for relationship in relationships:
        assert relationship.lazy == "raise"
    assert [c.name for c in relationships["comment"].local_columns] == ["comment_id"]
    assert [c.name for c in relationships["post"].local_columns] == ["post_id"]


def test_indexes() -> None:
    indexes = {str(i.name): i for i in _notifications().indexes}
    assert {name: [c.name for c in index.columns] for name, index in indexes.items()} == {
        "ix_notifications_slug": ["slug"],
        "ix_notifications_recipient_id_read_at": ["recipient_id", "read_at"],
        "uq_notifications_comment_recipient": ["comment_id", "recipient_id"],
        "uq_notifications_post_recipient": ["post_id", "recipient_id"],
    }
    assert {name: index.unique for name, index in indexes.items()} == {
        "ix_notifications_slug": True,
        "ix_notifications_recipient_id_read_at": False,
        "uq_notifications_comment_recipient": True,
        "uq_notifications_post_recipient": True,
    }
    comment_where = indexes["uq_notifications_comment_recipient"].dialect_options["postgresql"][
        "where"
    ]
    post_where = indexes["uq_notifications_post_recipient"].dialect_options["postgresql"]["where"]
    assert str(comment_where) == "comment_id IS NOT NULL"
    assert str(post_where) == "post_id IS NOT NULL"
