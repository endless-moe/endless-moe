from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data import comments as comments_module
from endless_moe.data import posts as posts_module
from endless_moe.services import purging as purging_module
from endless_moe.services.purging import PurgeCounts, purge_deleted_content


async def test_purge_deleted_content(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    posts = create_autospec(posts_module.purge_deleted_posts, return_value=2)
    comments = create_autospec(comments_module.purge_deleted_comments, return_value=5)
    monkeypatch.setattr(purging_module, "purge_deleted_posts", posts)
    monkeypatch.setattr(purging_module, "purge_deleted_comments", comments)
    post_edits = create_autospec(posts_module.purge_post_edits, return_value=3)
    comment_edits = create_autospec(comments_module.purge_comment_edits, return_value=4)
    monkeypatch.setattr(purging_module, "purge_post_edits", post_edits)
    monkeypatch.setattr(purging_module, "purge_comment_edits", comment_edits)
    order = MagicMock()
    order.attach_mock(posts, "purge_deleted_posts")
    order.attach_mock(comments, "purge_deleted_comments")
    order.attach_mock(post_edits, "purge_post_edits")
    order.attach_mock(comment_edits, "purge_comment_edits")
    order.attach_mock(session.commit, "commit")

    counts = await purge_deleted_content(
        cast(AsyncSession, session),
        now=datetime(2026, 11, 30, tzinfo=UTC),
        retention=timedelta(days=30),
    )

    assert counts == PurgeCounts(posts=2, comments=5, post_edits=3, comment_edits=4)
    # 30 days back for all four; one commit after them
    before = datetime(2026, 10, 31, tzinfo=UTC)
    assert order.mock_calls == [
        call.purge_deleted_posts(session, before=before),
        call.purge_deleted_comments(session, before=before),
        call.purge_post_edits(session, before=before),
        call.purge_comment_edits(session, before=before),
        call.commit(),
    ]
