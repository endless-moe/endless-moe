from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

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
from endless_moe.services import bookmarks as bookmarks_module
from endless_moe.services.bookmarks import (
    BookmarkCommentPage,
    BookmarkItemPage,
    BookmarkPostPage,
    BookmarkService,
    BookmarkState,
)
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

ACTOR = make_viewer(id=7)
REMOVED_AT = datetime(2026, 12, 18, tzinfo=UTC)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        bookmarks_module,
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
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.add_post_bookmark.return_value = None
    calls.delete_post_bookmark.return_value = None
    calls.add_comment_bookmark.return_value = None
    calls.delete_comment_bookmark.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> BookmarkService:
    return BookmarkService(session)


def _set_item(calls: SimpleNamespace, kind: str, **values: Any) -> Post | Comment:
    """Return post 3 or comment 12 by SomeOne, which the service then finds."""
    if kind == "post":
        post = make_post(id=3, **values)
        calls.get_post.return_value = post
        return post
    comment = make_comment(id=12, **values)
    calls.get_comment.return_value = comment
    return comment


async def _bookmark(service: BookmarkService, kind: str, post: Post) -> Post | Comment:
    if kind == "post":
        return await service.bookmark_post(ACTOR, "abc123")
    return await service.bookmark_comment(ACTOR, post, "cmt123")


async def _unbookmark(service: BookmarkService, kind: str, post: Post) -> Post | Comment:
    if kind == "post":
        return await service.unbookmark_post(ACTOR, "abc123")
    return await service.unbookmark_comment(ACTOR, post, "cmt123")


# `post` is the post a comment is looked up on


@pytest.mark.parametrize(("kind", "item_id"), [("post", 3), ("comment", 12)])
async def test_bookmark(
    service: BookmarkService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    kind: str,
    item_id: int,
) -> None:
    item = _set_item(calls, kind)

    assert await _bookmark(service, kind, post) is item

    lookups = {
        "post": call(session, "abc123"),
        "comment": call(session, post, "cmt123", with_users=True),
    }
    assert getattr(calls, f"get_{kind}").await_args_list == [lookups[kind]]
    add_bookmark = getattr(calls, f"add_{kind}_bookmark")
    add_bookmark.assert_awaited_once()
    kwargs = add_bookmark.await_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs[f"{kind}_id"] == item_id
    assert kwargs["at"].tzinfo is not None
    assert abs(datetime.now(UTC) - kwargs["at"]) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(("kind", "error"), [("post", PostNotFound), ("comment", CommentNotFound)])
async def test_bookmark_unknown(
    service: BookmarkService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    kind: str,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        await _bookmark(service, kind, post)

    getattr(calls, f"add_{kind}_bookmark").assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(("kind", "error"), [("post", PostNotFound), ("comment", CommentNotFound)])
async def test_bookmark_hidden(
    service: BookmarkService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    kind: str,
    error: type[Exception],
) -> None:
    # removed, and the actor is neither its author nor a holder of a removal grant
    _set_item(calls, kind, removed_at=REMOVED_AT)

    with pytest.raises(error):
        await _bookmark(service, kind, post)

    getattr(calls, f"add_{kind}_bookmark").assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(("kind", "item_id"), [("post", 3), ("comment", 12)])
async def test_unbookmark_hidden(
    service: BookmarkService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    kind: str,
    item_id: int,
) -> None:
    item = _set_item(calls, kind, removed_at=REMOVED_AT)

    assert await _unbookmark(service, kind, post) is item

    lookups = {
        "post": call(session, "abc123"),
        "comment": call(session, post, "cmt123", with_users=True),
    }
    assert getattr(calls, f"get_{kind}").await_args_list == [lookups[kind]]
    delete_bookmark = getattr(calls, f"delete_{kind}_bookmark")
    delete_bookmark.assert_awaited_once_with(session, user_id=7, **{f"{kind}_id": item_id})
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(("kind", "error"), [("post", PostNotFound), ("comment", CommentNotFound)])
async def test_unbookmark_unknown(
    service: BookmarkService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    kind: str,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        await _unbookmark(service, kind, post)

    getattr(calls, f"delete_{kind}_bookmark").assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_state_logged_out(
    service: BookmarkService, calls: SimpleNamespace, post: Post, comment: Comment
) -> None:
    assert await service.state(None, posts=[post], comments=[comment]) == BookmarkState()

    calls.list_bookmarked_post_ids.assert_not_awaited()
    calls.list_bookmarked_comment_ids.assert_not_awaited()


async def test_state(service: BookmarkService, session: MagicMock, calls: SimpleNamespace) -> None:
    calls.list_bookmarked_post_ids.return_value = {3}
    calls.list_bookmarked_comment_ids.return_value = {12}

    state = await service.state(
        ACTOR, posts=[make_post(id=3), make_post(id=5)], comments=[make_comment(id=12)]
    )

    assert state == BookmarkState(post_ids=frozenset({3}), comment_ids=frozenset({12}))
    assert isinstance(state.post_ids, frozenset)
    assert isinstance(state.comment_ids, frozenset)
    calls.list_bookmarked_post_ids.assert_awaited_once_with(session, user_id=7, post_ids=[3, 5])
    calls.list_bookmarked_comment_ids.assert_awaited_once_with(session, user_id=7, comment_ids=[12])


@pytest.mark.parametrize("before_page", [False, True])
async def test_posts_page(
    service: BookmarkService, session: MagicMock, calls: SimpleNamespace, before_page: bool
) -> None:
    removed = make_post(id=3, removed_at=REMOVED_AT)
    other = make_post(id=4)
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_bookmarked_posts.return_value = BookmarkedPostPage(
        [removed, other], next_after, prev_before
    )
    calls.count_new_comments.return_value = {4: 2}

    page = await service.posts_page(ACTOR, after, before)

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
    service: BookmarkService, session: MagicMock, calls: SimpleNamespace, before_page: bool
) -> None:
    removed = make_comment(id=12, removed_at=REMOVED_AT)
    own = make_comment(id=13, user=make_user(id=7))
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_bookmarked_comments.return_value = BookmarkedCommentPage(
        [removed, own], next_after, prev_before
    )

    page = await service.comments_page(ACTOR, after, before)

    assert page == BookmarkCommentPage(
        [removed, own], next_after, BookmarkState(comment_ids=frozenset({12, 13})), prev_before
    )
    calls.list_bookmarked_comments.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("before_page", [False, True])
async def test_items_page(
    service: BookmarkService, session: MagicMock, calls: SimpleNamespace, before_page: bool
) -> None:
    removed = make_post(id=3, removed_at=REMOVED_AT)
    comment = make_comment(id=13, user=make_user(id=7))
    other = make_post(id=4)
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_bookmarked_items.return_value = BookmarkedItemPage(
        [removed, comment, other], next_after, prev_before
    )
    calls.count_new_comments.return_value = {4: 2}

    page = await service.items_page(ACTOR, after, before)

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
