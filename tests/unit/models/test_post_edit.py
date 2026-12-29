import pytest
from sqlalchemy import Table

from endless_moe.models import Base, CommentEdit, PostEdit


def test_table_names() -> None:
    assert PostEdit.__tablename__ == "post_edits"
    assert CommentEdit.__tablename__ == "comment_edits"


@pytest.mark.parametrize(
    ("table", "column", "target"),
    [("post_edits", "post_id", "posts.id"), ("comment_edits", "comment_id", "comments.id")],
)
def test_foreign_key_restrict_indexed(table: str, column: str, target: str) -> None:
    edits: Table = Base.metadata.tables[table]
    (foreign_key,) = edits.c[column].foreign_keys
    assert foreign_key.target_fullname == target
    assert foreign_key.ondelete == "RESTRICT"
    assert edits.c[column].index is True


def test_post_edit_text_nullable() -> None:
    # link posts can have no text but comments always have some
    assert Base.metadata.tables["post_edits"].c.text.nullable is True
    assert Base.metadata.tables["comment_edits"].c.text.nullable is False
