from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

import pytest

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.votes import VotedCommentPage, VotedItemPage, VotedPostPage
from endless_moe.errors import Banned
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Comment, Post
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import votes as votes_module
from endless_moe.services.votes import (
    VoteCommentPage,
    VoteItemPage,
    VotePostPage,
    VoteService,
    VoteState,
    VotingNotAllowed,
)
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

ACTOR = make_viewer(id=7)
NOW = datetime.now(UTC)
RECENT = NOW - timedelta(days=1)
OLD = NOW - timedelta(days=31)

each_kind = pytest.mark.parametrize("kind", ["post", "comment"])
each_action = pytest.mark.parametrize("action", ["vote", "unvote"])
CURSOR = TimeCursor(RECENT)
NEXT = TimeCursor(RECENT - timedelta(hours=1))
PREV = TimeCursor(RECENT + timedelta(hours=1))
each_cursor = pytest.mark.parametrize(
    ("after", "before"), [(CURSOR, None), (None, CURSOR)], ids=["after", "before"]
)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        votes_module,
        "get_post",
        "get_comment",
        "lock_undeleted_user",
        "lock_item",
        "add_vote",
        "delete_vote",
        "count_votes",
        "list_voted_post_ids",
        "list_voted_comment_ids",
        "list_voted_posts",
        "list_voted_comments",
        "list_voted_items",
        "count_new_comments",
    )
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.lock_undeleted_user.return_value = True
    calls.lock_item.return_value = None
    calls.add_vote.return_value = None
    calls.delete_vote.return_value = None
    calls.count_votes.return_value = 4
    calls.list_voted_post_ids.return_value = set()
    calls.list_voted_comment_ids.return_value = set()
    return calls


@pytest.fixture
def service(session: MagicMock) -> VoteService:
    return VoteService(session, Settings(database_url="", redis_url=""))


def _set_item(calls: SimpleNamespace, kind: str, **values: Any) -> Post | Comment:
    """Make the service find post 3 or comment 12 and return it. It's a day old unless given."""
    values = {"created_at": RECENT} | values
    if kind == "post":
        post = make_post(id=3, **values)
        calls.get_post.return_value = post
        return post
    comment = make_comment(id=12, **values)
    calls.get_comment.return_value = comment
    return comment


async def _run(
    service: VoteService, action: str, kind: str, post: Post, actor: Viewer = ACTOR
) -> Post | Comment:
    """Vote or unvote. `post` is the post a comment is looked up on."""
    method = getattr(service, f"{action}_{kind}")
    args = ("abc123",) if kind == "post" else (post, "cmt123")
    item: Post | Comment = await method(actor, *args)
    return item


def _order(calls: SimpleNamespace, session: MagicMock) -> MagicMock:
    order = MagicMock()
    for name in (
        "get_post",
        "get_comment",
        "lock_undeleted_user",
        "lock_item",
        "add_vote",
        "delete_vote",
        "count_votes",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")
    return order


def _lookup(session: MagicMock, kind: str, post: Post) -> Any:
    if kind == "post":
        return call.get_post(session, "abc123")
    return call.get_comment(session, post, "cmt123", with_users=True)


@each_kind
async def test_vote(
    service: VoteService, session: MagicMock, calls: SimpleNamespace, post: Post, kind: str
) -> None:
    item = _set_item(calls, kind)
    order = _order(calls, session)

    assert await _run(service, "vote", kind, post) is item

    assert calls.add_vote.await_args is not None
    at = calls.add_vote.await_args.kwargs["at"]
    assert at.tzinfo is UTC
    assert abs(datetime.now(UTC) - at) < timedelta(minutes=1)
    assert order.mock_calls == [
        _lookup(session, kind, post),
        call.lock_undeleted_user(session, 7),
        call.lock_item(session, item),
        call.add_vote(session, item, user_id=7, at=at),
        call.count_votes(session, item),
        call.commit(),
    ]
    assert item.vote_count == 4


@each_kind
async def test_unvote(
    service: VoteService, session: MagicMock, calls: SimpleNamespace, post: Post, kind: str
) -> None:
    item = _set_item(calls, kind)
    order = _order(calls, session)

    assert await _run(service, "unvote", kind, post) is item

    assert order.mock_calls == [
        _lookup(session, kind, post),
        call.lock_undeleted_user(session, 7),
        call.lock_item(session, item),
        call.delete_vote(session, item, user_id=7),
        call.count_votes(session, item),
        call.commit(),
    ]
    assert item.vote_count == 4


@pytest.mark.parametrize(
    ("actor", "values"),
    [
        (ACTOR, {"user": make_user(id=7)}),
        (make_viewer(Grant.POST_REMOVE, Grant.COMMENT_REMOVE), {"removed_at": RECENT}),
        (make_viewer(is_admin=True), {"deleted_at": RECENT}),
        (ACTOR, {"created_at": OLD}),
        (ACTOR, {"voting_closed": True}),
    ],
    ids=["own", "removed", "deleted", "past_period", "closed"],
)
@each_kind
@each_action
async def test_vote_refused(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    action: str,
    kind: str,
    actor: Viewer,
    values: dict[str, Any],
) -> None:
    item = _set_item(calls, kind, vote_count=2, **values)

    with pytest.raises(VotingNotAllowed) as raised:
        await _run(service, action, kind, post, actor)

    assert raised.value.slug == item.slug
    # checked after the lock because the item can change during the wait
    calls.lock_item.assert_awaited_once_with(session, item)
    assert item.vote_count == 2
    calls.add_vote.assert_not_awaited()
    calls.delete_vote.assert_not_awaited()
    session.commit.assert_not_awaited()


@each_kind
@each_action
async def test_vote_account_deleted_during_request(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    action: str,
    kind: str,
) -> None:
    item = _set_item(calls, kind, vote_count=2)
    calls.lock_undeleted_user.return_value = False

    with pytest.raises(VotingNotAllowed) as raised:
        await _run(service, action, kind, post)

    assert raised.value.slug == item.slug
    calls.lock_undeleted_user.assert_awaited_once_with(session, 7)
    assert item.vote_count == 2
    calls.lock_item.assert_not_awaited()
    calls.add_vote.assert_not_awaited()
    calls.delete_vote.assert_not_awaited()
    session.commit.assert_not_awaited()


@each_kind
@each_action
async def test_vote_banned(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    action: str,
    kind: str,
) -> None:
    with pytest.raises(Banned):
        await _run(service, action, kind, post, make_viewer(banned=True))

    calls.get_post.assert_not_awaited()
    calls.get_comment.assert_not_awaited()
    calls.lock_item.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(("kind", "error"), [("post", PostNotFound), ("comment", CommentNotFound)])
@pytest.mark.parametrize("removed", [False, True], ids=["unknown", "removed"])
@each_action
async def test_vote_not_visible(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    action: str,
    removed: bool,
    kind: str,
    error: type[Exception],
) -> None:
    item = _set_item(calls, kind, removed_at=RECENT)
    getattr(calls, f"get_{kind}").return_value = item if removed else None

    with pytest.raises(error):
        await _run(service, action, kind, post)

    calls.lock_item.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_state(service: VoteService, session: MagicMock, calls: SimpleNamespace) -> None:
    own = make_user(id=7)
    posts = [
        make_post(id=1, created_at=RECENT),
        make_post(id=2, created_at=RECENT, user=own),
        make_post(id=3, created_at=RECENT, removed_at=RECENT),
        make_post(id=4, created_at=RECENT, voting_closed=True),
    ]
    comments = [
        make_comment(id=11, created_at=RECENT),
        make_comment(id=12, created_at=RECENT, user=own),
        make_comment(id=13, created_at=RECENT, removed_at=RECENT),
        make_comment(id=14, created_at=RECENT, voting_closed=True),
    ]
    calls.list_voted_post_ids.return_value = {1}
    calls.list_voted_comment_ids.return_value = {11}

    state = await service.state(ACTOR, posts=posts, comments=comments)

    assert state == VoteState(
        open_post_ids=frozenset({1}),
        open_comment_ids=frozenset({11}),
        post_ids=frozenset({1}),
        comment_ids=frozenset({11}),
    )
    calls.list_voted_post_ids.assert_awaited_once_with(session, user_id=7, post_ids={1})
    calls.list_voted_comment_ids.assert_awaited_once_with(session, user_id=7, comment_ids={11})


@pytest.mark.parametrize("viewer", [None, make_viewer(banned=True)], ids=["logged_out", "banned"])
async def test_state_cant_vote(
    service: VoteService, calls: SimpleNamespace, viewer: Viewer | None
) -> None:
    state = await service.state(
        viewer, posts=[make_post(created_at=RECENT)], comments=[make_comment(created_at=RECENT)]
    )

    assert state == VoteState()
    calls.list_voted_post_ids.assert_not_awaited()
    calls.list_voted_comment_ids.assert_not_awaited()


@each_cursor
async def test_posts_page(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> None:
    # the daily job hasn't closed the old one yet
    posts = [make_post(id=3, created_at=RECENT), make_post(id=4, created_at=OLD)]
    calls.list_voted_posts.return_value = VotedPostPage(posts, NEXT, PREV)
    calls.count_new_comments.return_value = {4: 2}
    calls.list_voted_post_ids.return_value = {3}

    page = await service.posts_page(ACTOR, after, before)

    state = VoteState(open_post_ids=frozenset({3}), post_ids=frozenset({3}))
    assert page == VotePostPage(posts, NEXT, {4: 2}, state, PREV)
    calls.list_voted_posts.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 4])
    session.commit.assert_not_awaited()


@each_cursor
async def test_comments_page(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> None:
    comments = [make_comment(id=12, created_at=RECENT), make_comment(id=13, created_at=OLD)]
    calls.list_voted_comments.return_value = VotedCommentPage(comments, NEXT, PREV)
    calls.list_voted_comment_ids.return_value = {12}

    page = await service.comments_page(ACTOR, after, before)

    state = VoteState(open_comment_ids=frozenset({12}), comment_ids=frozenset({12}))
    assert page == VoteCommentPage(comments, NEXT, state, PREV)
    calls.list_voted_comments.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    session.commit.assert_not_awaited()


@each_cursor
async def test_items_page(
    service: VoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> None:
    items: list[Post | Comment] = [
        make_post(id=3, created_at=RECENT),
        make_comment(id=12, created_at=RECENT),
        make_post(id=4, created_at=OLD),
    ]
    calls.list_voted_items.return_value = VotedItemPage(items, NEXT, PREV)
    calls.count_new_comments.return_value = {4: 2}
    calls.list_voted_post_ids.return_value = {3}
    calls.list_voted_comment_ids.return_value = {12}

    page = await service.items_page(ACTOR, after, before)

    state = VoteState(
        open_post_ids=frozenset({3}),
        open_comment_ids=frozenset({12}),
        post_ids=frozenset({3}),
        comment_ids=frozenset({12}),
    )
    assert page == VoteItemPage(items, NEXT, {4: 2}, state, PREV)
    calls.list_voted_items.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 4])
    session.commit.assert_not_awaited()
