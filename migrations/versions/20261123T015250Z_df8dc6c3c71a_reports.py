"""
Add reports: reports, report reasons with six seeded, reason choices

Revision ID: df8dc6c3c71a
Revises: 976b6bdbae86
Create Date: 2026-11-23 01:52:50.102756+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# label and slug, in position order; slugs are fixed so every database has the same ones
SEED_REASONS = (
    ("Spam", "k7qz"),
    ("Harassment or abuse", "3hfa"),
    ("Illegal content", "w9nd"),
    ("Not safe for work", "r2xp"),
    ("Untagged or improperly tagged spoilers", "m4cv"),
    ("Wrong group or tags", "b6tm"),
)

revision: str = "df8dc6c3c71a"
down_revision: str | Sequence[str] | None = "976b6bdbae86"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    report_reasons = op.create_table(
        "report_reasons",
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_reasons")),
    )
    op.create_index(op.f("ix_report_reasons_slug"), "report_reasons", ["slug"], unique=True)
    op.bulk_insert(
        report_reasons,
        [
            {"label": label, "slug": slug, "position": position}
            for position, (label, slug) in enumerate(SEED_REASONS, start=1)
        ],
    )
    op.create_table(
        "reports",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("reporter_id", sa.BigInteger(), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=True),
        sa.Column("comment_id", sa.BigInteger(), nullable=True),
        sa.Column("text", sa.String(length=500), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(), nullable=True),
        sa.Column("closed_by_id", sa.BigInteger(), nullable=True),
        sa.Column("reporter_revealed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.CheckConstraint(
            "(closed_at IS NULL) = (outcome IS NULL)", name=op.f("ck_reports_outcome_with_closed")
        ),
        sa.CheckConstraint(
            "(post_id IS NULL) <> (comment_id IS NULL)", name=op.f("ck_reports_one_item")
        ),
        sa.ForeignKeyConstraint(
            ["closed_by_id"],
            ["users.id"],
            name=op.f("fk_reports_closed_by_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["comment_id"],
            ["comments.id"],
            name=op.f("fk_reports_comment_id_comments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"], ["posts.id"], name=op.f("fk_reports_post_id_posts"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["reporter_id"],
            ["users.id"],
            name=op.f("fk_reports_reporter_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reports")),
    )
    op.create_index(
        "ix_reports_open_comment_id",
        "reports",
        ["comment_id"],
        unique=False,
        postgresql_where=sa.text("closed_at IS NULL AND comment_id IS NOT NULL"),
    )
    op.create_index(
        "ix_reports_open_post_id",
        "reports",
        ["post_id"],
        unique=False,
        postgresql_where=sa.text("closed_at IS NULL AND post_id IS NOT NULL"),
    )
    op.create_index(op.f("ix_reports_slug"), "reports", ["slug"], unique=True)
    op.create_index(
        "uq_reports_open_reporter_comment",
        "reports",
        ["reporter_id", "comment_id"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.create_index(
        "uq_reports_open_reporter_post",
        "reports",
        ["reporter_id", "post_id"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.create_table(
        "report_reason_choices",
        sa.Column("report_id", sa.BigInteger(), nullable=False),
        sa.Column("reason_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["reason_id"],
            ["report_reasons.id"],
            name=op.f("fk_report_reason_choices_reason_id_report_reasons"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["reports.id"],
            name=op.f("fk_report_reason_choices_report_id_reports"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("report_id", "reason_id", name=op.f("pk_report_reason_choices")),
    )


def downgrade() -> None:
    op.drop_table("report_reason_choices")
    op.drop_index(
        "uq_reports_open_reporter_post",
        table_name="reports",
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.drop_index(
        "uq_reports_open_reporter_comment",
        table_name="reports",
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.drop_index(op.f("ix_reports_slug"), table_name="reports")
    op.drop_index(
        "ix_reports_open_post_id",
        table_name="reports",
        postgresql_where=sa.text("closed_at IS NULL AND post_id IS NOT NULL"),
    )
    op.drop_index(
        "ix_reports_open_comment_id",
        table_name="reports",
        postgresql_where=sa.text("closed_at IS NULL AND comment_id IS NOT NULL"),
    )
    op.drop_table("reports")
    op.drop_index(op.f("ix_report_reasons_slug"), table_name="report_reasons")
    op.drop_table("report_reasons")
