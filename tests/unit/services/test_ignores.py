from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec

import pytest

from endless_moe.data.ignores import IgnoredPostPage
from endless_moe.data.posts import PostNotFound
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Post
from endless_moe.models.viewer import Viewer
from endless_moe.services import ignores as ignores_module
from endless_moe.services.ignores import IgnorePage, IgnoreService

_PATCHED = (
    "get_post",
    "add_post_ignore",
    "delete_post_ignore",
    "list_ignored_post_ids",
    "list_ignored_posts",
    "count_new_comments",
)

REMOVED_AT = datetime(2026, 12, 20, tzinfo=UTC)


@dataclass
class Calls:
    """The functions `IgnoreService` calls, each replaced by an autospecced mock."""

    get_post: MagicMock
    add_post_ignore: MagicMock
    delete_post_ignore: MagicMock
    list_ignored_post_ids: MagicMock
    list_ignored_posts: MagicMock
    count_new_comments: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(ignores_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(ignores_module, name, mock)
    calls = Calls(**mocks)
    calls.add_post_ignore.return_value = None
    calls.delete_post_ignore.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> IgnoreService:
    return IgnoreService(session)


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


async def test_ignore_post(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    post = _post()
    calls.get_post.return_value = post

    assert await service.ignore_post(actor, "abc123") is post

    calls.get_post.assert_awaited_once_with(session, "abc123")
    calls.add_post_ignore.assert_awaited_once()
    assert calls.add_post_ignore.await_args is not None
    kwargs = calls.add_post_ignore.await_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs["post_id"] == 3
    assert kwargs["at"].tzinfo is not None
    assert abs(datetime.now(UTC) - kwargs["at"]) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


async def test_ignore_post_unknown(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.ignore_post(actor, "abc123")

    calls.add_post_ignore.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_ignore_post_hidden(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    # removed, and the actor is neither its author nor a holder of its group
    calls.get_post.return_value = _post(removed=True)

    with pytest.raises(PostNotFound):
        await service.ignore_post(actor, "abc123")

    calls.add_post_ignore.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_unignore_post_hidden(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    post = _post(removed=True)
    calls.get_post.return_value = post

    assert await service.unignore_post(actor, "abc123") is post

    calls.get_post.assert_awaited_once_with(session, "abc123")
    calls.delete_post_ignore.assert_awaited_once_with(session, user_id=7, post_id=3)
    session.commit.assert_awaited_once()


async def test_unignore_post_unknown(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.unignore_post(actor, "abc123")

    calls.delete_post_ignore.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_ignored_logged_out(service: IgnoreService, calls: Calls) -> None:
    assert await service.ignored(None, [_post()]) == frozenset()

    calls.list_ignored_post_ids.assert_not_awaited()


async def test_ignored(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.list_ignored_post_ids.return_value = {3}
    other = Post(id=5, slug="def456", user_id=9, title="Dungeon Meshi")

    ignored = await service.ignored(actor, [_post(), other])

    assert ignored == frozenset({3})
    assert isinstance(ignored, frozenset)
    calls.list_ignored_post_ids.assert_awaited_once_with(session, user_id=7, post_ids=[3, 5])


@pytest.mark.parametrize("before_page", [False, True])
async def test_page(
    service: IgnoreService, session: MagicMock, calls: Calls, actor: Viewer, before_page: bool
) -> None:
    removed = _post(removed=True)
    other = Post(id=4, slug="def456", user_id=9, title="Dungeon Meshi")
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_ignored_posts.return_value = IgnoredPostPage(
        [removed, other], next_after, prev_before
    )
    calls.count_new_comments.return_value = {4: 2}

    page = await service.page(actor, after, before)

    assert page == IgnorePage([removed, other], next_after, {4: 2}, prev_before)
    calls.list_ignored_posts.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 4])
    session.commit.assert_not_awaited()
