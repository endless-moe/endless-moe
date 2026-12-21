from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec

import pytest

from endless_moe.data.bookmarks import (
    BookmarkedCommentPage,
    BookmarkedItemPage,
    BookmarkedPostPage,
)
from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Comment, Post
from endless_moe.models.viewer import Viewer
from endless_moe.services import bookmarks as bookmarks_module
from endless_moe.services.bookmarks import (
    BookmarkCommentPage,
    BookmarkItemPage,
    BookmarkPostPage,
    BookmarkService,
    BookmarkState,
)

_PATCHED = (
    "get_post",
    "get_comment",
    "add_post_bookmark",
    "delete_post_bookmark",
    "add_comment_bookmark",
    "delete_comment_bookmark",
    "list_bookmarked_post_ids",
    "list_bookmarked_comment_ids",
    "list_bookmarked_posts",
    "list_bookmarked_comments",
    "list_bookmarked_items",
    "count_new_comments",
)

REMOVED_AT = datetime(2026, 12, 18, tzinfo=UTC)


@dataclass
class Calls:
    """The functions `BookmarkService` calls, each replaced by an autospecced mock."""

    get_post: MagicMock
    get_comment: MagicMock
    add_post_bookmark: MagicMock
    delete_post_bookmark: MagicMock
    add_comment_bookmark: MagicMock
    delete_comment_bookmark: MagicMock
    list_bookmarked_post_ids: MagicMock
    list_bookmarked_comment_ids: MagicMock
    list_bookmarked_posts: MagicMock
    list_bookmarked_comments: MagicMock
    list_bookmarked_items: MagicMock
    count_new_comments: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(bookmarks_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(bookmarks_module, name, mock)
    calls = Calls(**mocks)
    calls.add_post_bookmark.return_value = None
    calls.delete_post_bookmark.return_value = None
    calls.add_comment_bookmark.return_value = None
    calls.delete_comment_bookmark.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> BookmarkService:
    return BookmarkService(session)


@pytest.fixture
def actor() -> Viewer:
    return Viewer(id=7, username="Reader", is_admin=False, grants=frozenset(), ban=None)


def _post(*, removed: bool = False) -> Post:
    return Post(
        id=3,
        slug="abc123",
        user_id=9,
        title="Frieren",
        removed_at=REMOVED_AT if removed else None,
    )


def _comment(*, removed: bool = False) -> Comment:
    return Comment(
        id=12,
        slug="cmt123",
        post_id=3,
        user_id=9,
        text="Hi",
        removed_at=REMOVED_AT if removed else None,
    )


async def test_bookmark_post(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    post = _post()
    calls.get_post.return_value = post

    assert await service.bookmark_post(actor, "abc123") is post

    calls.get_post.assert_awaited_once_with(session, "abc123")
    calls.add_post_bookmark.assert_awaited_once()
    assert calls.add_post_bookmark.await_args is not None
    kwargs = calls.add_post_bookmark.await_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs["post_id"] == 3
    assert kwargs["at"].tzinfo is not None
    assert abs(datetime.now(UTC) - kwargs["at"]) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


async def test_bookmark_post_unknown(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.bookmark_post(actor, "abc123")

    calls.add_post_bookmark.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_bookmark_post_hidden(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_post.return_value = _post(removed=True)

    with pytest.raises(PostNotFound):
        await service.bookmark_post(actor, "abc123")

    calls.add_post_bookmark.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_unbookmark_post_hidden(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    post = _post(removed=True)
    calls.get_post.return_value = post

    assert await service.unbookmark_post(actor, "abc123") is post

    calls.delete_post_bookmark.assert_awaited_once_with(session, user_id=7, post_id=3)
    session.commit.assert_awaited_once()


async def test_unbookmark_post_unknown(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.unbookmark_post(actor, "abc123")

    calls.delete_post_bookmark.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_bookmark_comment(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    post = _post()
    comment = _comment()
    calls.get_comment.return_value = comment

    assert await service.bookmark_comment(actor, post, "cmt123") is comment

    calls.get_comment.assert_awaited_once_with(session, post, "cmt123", with_users=True)
    assert calls.add_comment_bookmark.await_args is not None
    kwargs = calls.add_comment_bookmark.await_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs["comment_id"] == 12
    assert kwargs["at"].tzinfo is not None
    assert abs(datetime.now(UTC) - kwargs["at"]) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


async def test_bookmark_comment_unknown(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.bookmark_comment(actor, _post(), "cmt123")

    calls.add_comment_bookmark.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_bookmark_comment_hidden(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_comment.return_value = _comment(removed=True)

    with pytest.raises(CommentNotFound):
        await service.bookmark_comment(actor, _post(), "cmt123")

    calls.add_comment_bookmark.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_unbookmark_comment_hidden(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    post = _post()
    comment = _comment(removed=True)
    calls.get_comment.return_value = comment

    assert await service.unbookmark_comment(actor, post, "cmt123") is comment

    calls.get_comment.assert_awaited_once_with(session, post, "cmt123", with_users=True)
    calls.delete_comment_bookmark.assert_awaited_once_with(session, user_id=7, comment_id=12)
    session.commit.assert_awaited_once()


async def test_unbookmark_comment_unknown(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.unbookmark_comment(actor, _post(), "cmt123")

    calls.delete_comment_bookmark.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_state_logged_out(service: BookmarkService, calls: Calls) -> None:
    assert await service.state(None, posts=[_post()], comments=[_comment()]) == BookmarkState()

    calls.list_bookmarked_post_ids.assert_not_awaited()
    calls.list_bookmarked_comment_ids.assert_not_awaited()


async def test_state(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.list_bookmarked_post_ids.return_value = {3}
    calls.list_bookmarked_comment_ids.return_value = {12}
    other = Post(id=5, slug="def456", user_id=9, title="Dungeon Meshi")

    state = await service.state(actor, posts=[_post(), other], comments=[_comment()])

    assert state == BookmarkState(post_ids=frozenset({3}), comment_ids=frozenset({12}))
    assert isinstance(state.post_ids, frozenset)
    assert isinstance(state.comment_ids, frozenset)
    calls.list_bookmarked_post_ids.assert_awaited_once_with(session, user_id=7, post_ids=[3, 5])
    calls.list_bookmarked_comment_ids.assert_awaited_once_with(session, user_id=7, comment_ids=[12])


@pytest.mark.parametrize("before_page", [False, True])
async def test_posts_page(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer, before_page: bool
) -> None:
    removed = _post(removed=True)
    other = Post(id=4, slug="def456", user_id=9, title="Dungeon Meshi")
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_bookmarked_posts.return_value = BookmarkedPostPage(
        [removed, other], next_after, prev_before
    )
    calls.count_new_comments.return_value = {4: 2}

    page = await service.posts_page(actor, after, before)

    assert page == BookmarkPostPage(
        [removed, other],
        next_after,
        {4: 2},
        BookmarkState(post_ids=frozenset({3, 4})),
        prev_before,
    )
    calls.list_bookmarked_posts.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 4])
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("before_page", [False, True])
async def test_comments_page(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer, before_page: bool
) -> None:
    removed = _comment(removed=True)
    other = Comment(id=13, slug="cmt456", post_id=3, user_id=7, text="Mine")
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_bookmarked_comments.return_value = BookmarkedCommentPage(
        [removed, other], next_after, prev_before
    )

    page = await service.comments_page(actor, after, before)

    assert page == BookmarkCommentPage(
        [removed, other], next_after, BookmarkState(comment_ids=frozenset({12, 13})), prev_before
    )
    calls.list_bookmarked_comments.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("before_page", [False, True])
async def test_items_page(
    service: BookmarkService, session: MagicMock, calls: Calls, actor: Viewer, before_page: bool
) -> None:
    removed = _post(removed=True)
    comment = Comment(id=13, slug="cmt456", post_id=3, user_id=7, text="Mine")
    other = Post(id=4, slug="def456", user_id=9, title="Dungeon Meshi")
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_bookmarked_items.return_value = BookmarkedItemPage(
        [removed, comment, other], next_after, prev_before
    )
    calls.count_new_comments.return_value = {4: 2}

    page = await service.items_page(actor, after, before)

    assert page == BookmarkItemPage(
        [removed, comment, other],
        next_after,
        {4: 2},
        BookmarkState(post_ids=frozenset({3, 4}), comment_ids=frozenset({13})),
        prev_before,
    )
    calls.list_bookmarked_items.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 4])
    session.commit.assert_not_awaited()
