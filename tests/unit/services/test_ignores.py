from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from endless_moe.data.ignores import IgnoredPostPage
from endless_moe.data.posts import PostNotFound
from endless_moe.lib.cursors import TimeCursor
from endless_moe.services import ignores as ignores_module
from endless_moe.services.ignores import IgnorePage, IgnoreService
from tests.unit.builders import make_post, make_viewer
from tests.unit.mocks import patch_calls

ACTOR = make_viewer(id=7)
REMOVED_AT = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        ignores_module,
        "get_post",
        "add_post_ignore",
        "delete_post_ignore",
        "list_ignored_post_ids",
        "list_ignored_posts",
        "count_new_comments",
    )
    calls.add_post_ignore.return_value = None
    calls.delete_post_ignore.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> IgnoreService:
    return IgnoreService(session)


async def test_ignore_post(
    service: IgnoreService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3)
    calls.get_post.return_value = post

    assert await service.ignore_post(ACTOR, "abc123") is post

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
    service: IgnoreService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.ignore_post(ACTOR, "abc123")

    calls.add_post_ignore.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_ignore_post_hidden(
    service: IgnoreService, session: MagicMock, calls: SimpleNamespace
) -> None:
    # removed, and the actor is neither its author nor a holder of its group
    calls.get_post.return_value = make_post(id=3, removed_at=REMOVED_AT)

    with pytest.raises(PostNotFound):
        await service.ignore_post(ACTOR, "abc123")

    calls.add_post_ignore.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_unignore_post_hidden(
    service: IgnoreService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, removed_at=REMOVED_AT)
    calls.get_post.return_value = post

    assert await service.unignore_post(ACTOR, "abc123") is post

    calls.get_post.assert_awaited_once_with(session, "abc123")
    calls.delete_post_ignore.assert_awaited_once_with(session, user_id=7, post_id=3)
    session.commit.assert_awaited_once()


async def test_unignore_post_unknown(
    service: IgnoreService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.unignore_post(ACTOR, "abc123")

    calls.delete_post_ignore.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_ignored_logged_out(service: IgnoreService, calls: SimpleNamespace) -> None:
    assert await service.ignored(None, [make_post(id=3)]) == frozenset()

    calls.list_ignored_post_ids.assert_not_awaited()


async def test_ignored(service: IgnoreService, session: MagicMock, calls: SimpleNamespace) -> None:
    calls.list_ignored_post_ids.return_value = {3}
    other = make_post(id=5)

    ignored = await service.ignored(ACTOR, [make_post(id=3), other])

    assert ignored == frozenset({3})
    assert isinstance(ignored, frozenset)
    calls.list_ignored_post_ids.assert_awaited_once_with(session, user_id=7, post_ids=[3, 5])


@pytest.mark.parametrize("before_page", [False, True])
async def test_page(
    service: IgnoreService, session: MagicMock, calls: SimpleNamespace, before_page: bool
) -> None:
    removed = make_post(id=3, removed_at=REMOVED_AT)
    other = make_post(id=4)
    cursor = TimeCursor(REMOVED_AT)
    # the service passes either cursor through as given
    after, before = (None, cursor) if before_page else (cursor, None)
    next_after = TimeCursor(REMOVED_AT - timedelta(days=1))
    prev_before = TimeCursor(REMOVED_AT + timedelta(days=1))
    calls.list_ignored_posts.return_value = IgnoredPostPage(
        [removed, other], next_after, prev_before
    )
    calls.count_new_comments.return_value = {4: 2}

    page = await service.page(ACTOR, after, before)

    assert page == IgnorePage([removed, other], next_after, {4: 2}, prev_before)
    calls.list_ignored_posts.assert_awaited_once_with(
        session, user_id=7, limit=25, after=after, before=before
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 4])
    session.commit.assert_not_awaited()
