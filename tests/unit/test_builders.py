from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from endless_moe.models import Comment, Post
from tests.unit.builders import make_comment, make_post, make_thread, make_user

AT = datetime(2026, 10, 20, tzinfo=UTC)


def test_make_thread() -> None:
    parent = make_comment(id=1, text_html="<p>Stored</p>")
    reply = make_comment(id=2, parent_id=1)
    other = make_comment(id=3, text="Hi")

    thread = make_thread(parent, reply, other, text_html="<p>Post</p>", hidden={2})

    nodes = {t.node.comment.id: t.node for t in thread.tokens if t.node is not None}
    assert {id: node.text_html for id, node in nodes.items()} == {
        1: "<p>Stored</p>",
        2: None,
        3: "<p>Hi</p>",
    }
    assert nodes[2].parent is nodes[1]
    assert thread.text_html == "<p>Post</p>"
    assert thread.count == 3


def test_make_thread_counts_live_comments() -> None:
    thread = make_thread(
        make_comment(id=1), make_comment(id=2, deleted_at=AT), make_comment(id=3, removed_at=AT)
    )

    assert thread.count == 1


@pytest.mark.parametrize("build", [make_post, make_comment])
def test_removed_by_id_follows_removed_by(build: Callable[..., Post | Comment]) -> None:
    remover = make_user(id=5)

    assert build(removed_by=remover).removed_by_id == 5
    assert build(removed_by=remover, removed_by_id=6).removed_by_id == 6
    assert build().removed_by_id is None
