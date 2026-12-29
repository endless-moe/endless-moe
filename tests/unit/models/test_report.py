import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, Report, ReportReason, ReportReasonChoice
from endless_moe.models.report import (
    REASON_DESCRIPTION_MAX_LENGTH,
    REASON_LABEL_MAX_LENGTH,
    REPORT_TEXT_MAX_LENGTH,
    ReportOutcome,
    validate_report_text,
)


def _table(name: str) -> Table:
    return Base.metadata.tables[name]


def _ddl(name: str) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(CreateTable(_table(name)).compile(dialect=dialect))


def test_max_lengths() -> None:
    assert REASON_LABEL_MAX_LENGTH == 100
    assert REASON_DESCRIPTION_MAX_LENGTH == 300
    assert REPORT_TEXT_MAX_LENGTH == 500


def test_outcome_values() -> None:
    assert [outcome.value for outcome in ReportOutcome] == ["removed", "approved", "deleted"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("  x  ", "x"), ("", None), ("  ", None), ("a" * 500, "a" * 500)],
)
def test_validate_report_text(value: str, expected: str | None) -> None:
    assert validate_report_text(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("a" * 501, "Details may be at most 500 characters."),
        ("a\nb", "Details can't contain line breaks or control characters."),
        ("a\x00b", "Details can't contain line breaks or control characters."),
    ],
)
def test_validate_report_text_rejects(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_report_text(value)


def test_reason_table_name_and_slug_length() -> None:
    assert ReportReason.__tablename__ == "report_reasons"
    assert ReportReason.slug_length == 4


def test_reason_columns() -> None:
    columns = _table("report_reasons").c
    assert set(columns.keys()) == {"id", "slug", "label", "description", "position", "retired_at"}
    for name in ("slug", "label", "position"):
        assert not columns[name].nullable
    for name in ("description", "retired_at"):
        assert columns[name].nullable
    assert columns.slug.unique
    ddl = _ddl("report_reasons")
    assert "label VARCHAR(100) NOT NULL" in ddl
    assert "description VARCHAR(300)," in ddl
    assert "position INTEGER NOT NULL" in ddl
    assert "retired_at TIMESTAMP WITH TIME ZONE" in ddl


def test_reason_indexes() -> None:
    indexes = {i.name: [c.name for c in i.columns] for i in _table("report_reasons").indexes}
    assert indexes == {"ix_report_reasons_slug": ["slug"]}


def test_report_table_name_and_slug_length() -> None:
    assert Report.__tablename__ == "reports"
    assert Report.slug_length == 8


def test_report_columns() -> None:
    columns = _table("reports").c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "created_at",
        "reporter_id",
        "post_id",
        "comment_id",
        "text",
        "closed_at",
        "outcome",
        "closed_by_id",
        "reporter_revealed_at",
    }
    for name in ("slug", "created_at", "reporter_id"):
        assert not columns[name].nullable
    for name in (
        "post_id",
        "comment_id",
        "text",
        "closed_at",
        "outcome",
        "closed_by_id",
        "reporter_revealed_at",
    ):
        assert columns[name].nullable
    assert columns.slug.unique
    ddl = _ddl("reports")
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "text VARCHAR(500)," in ddl
    assert "closed_at TIMESTAMP WITH TIME ZONE," in ddl
    assert "outcome VARCHAR," in ddl
    assert "reporter_revealed_at TIMESTAMP WITH TIME ZONE," in ddl


def test_report_checks() -> None:
    ddl = _ddl("reports")
    assert "CONSTRAINT ck_reports_one_item CHECK ((post_id IS NULL) <> (comment_id IS NULL))" in ddl
    assert (
        "CONSTRAINT ck_reports_outcome_with_closed CHECK ((closed_at IS NULL) = (outcome IS NULL))"
        in ddl
    )
    # a new outcome can be added without a migration
    assert ddl.count("CHECK") == 2


def test_report_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _table("reports").foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "reporter_id": "users.id",
        "post_id": "posts.id",
        "comment_id": "comments.id",
        "closed_by_id": "users.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_report_indexes() -> None:
    indexes = {str(index.name): index for index in _table("reports").indexes}
    assert set(indexes) == {
        "ix_reports_slug",
        "uq_reports_open_reporter_post",
        "uq_reports_open_reporter_comment",
        "ix_reports_open_post_id",
        "ix_reports_open_comment_id",
    }
    expected = {
        "uq_reports_open_reporter_post": (["reporter_id", "post_id"], True, "closed_at IS NULL"),
        "uq_reports_open_reporter_comment": (
            ["reporter_id", "comment_id"],
            True,
            "closed_at IS NULL",
        ),
        "ix_reports_open_post_id": (
            ["post_id"],
            False,
            "closed_at IS NULL AND post_id IS NOT NULL",
        ),
        "ix_reports_open_comment_id": (
            ["comment_id"],
            False,
            "closed_at IS NULL AND comment_id IS NOT NULL",
        ),
    }
    for name, (columns, unique, where) in expected.items():
        index = indexes[name]
        assert [column.name for column in index.columns] == columns
        assert bool(index.unique) is unique
        assert str(index.dialect_options["postgresql"]["where"]) == where


def test_report_relationships_never_lazy_load() -> None:
    relationships = Report.__mapper__.relationships
    assert set(relationships.keys()) == {"reporter", "post", "comment", "reasons"}
    for relationship in relationships:
        assert relationship.lazy == "raise"
    assert [c.name for c in relationships["reporter"].local_columns] == ["reporter_id"]
    assert [c.name for c in relationships["post"].local_columns] == ["post_id"]
    assert [c.name for c in relationships["comment"].local_columns] == ["comment_id"]
    reasons = relationships["reasons"]
    assert reasons.secondary is _table("report_reason_choices")
    assert reasons.mapper.class_ is ReportReason
    assert reasons.viewonly
    assert reasons.order_by
    assert [str(column) for column in reasons.order_by] == ["report_reasons.position"]


def test_choice_table() -> None:
    assert ReportReasonChoice.__tablename__ == "report_reason_choices"
    table = _table("report_reason_choices")
    assert set(table.c.keys()) == {"report_id", "reason_id"}
    assert [column.name for column in table.primary_key.columns] == ["report_id", "reason_id"]
    keys = {fk.parent.name: fk for fk in table.foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "report_id": "reports.id",
        "reason_id": "report_reasons.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"
