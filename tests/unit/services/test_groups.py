from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.groups import GroupNotFound
from endless_moe.models import Group
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import groups as groups_module
from endless_moe.services.groups import GroupService
from tests.unit.builders import make_viewer
from tests.unit.mocks import patch_calls

ACTOR = make_viewer(id=7)

type Operation = Callable[[GroupService, Viewer, str], Awaitable[Group]]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        groups_module,
        "get_group",
        "list_groups",
        "add_group_subscription",
        "delete_group_subscription",
        "list_subscribed_group_paths",
        "set_group_listing_default",
        "delete_group_listing_default",
    )
    calls.get_group.return_value = Group(id=3, path="anime")
    calls.add_group_subscription.return_value = None
    calls.delete_group_subscription.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> GroupService:
    return GroupService(session)


async def _set_listing_default(service: GroupService, actor: Viewer, path: str) -> Group:
    return await service.set_listing_default(actor, path, ListingView())


async def test_subscribe(service: GroupService, session: MagicMock, calls: SimpleNamespace) -> None:
    assert await service.subscribe(ACTOR, "Anime") is calls.get_group.return_value

    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.add_group_subscription.assert_awaited_once()
    assert calls.add_group_subscription.await_args is not None
    kwargs = calls.add_group_subscription.await_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs["group_id"] == 3
    assert kwargs["at"].tzinfo is not None
    assert abs(datetime.now(UTC) - kwargs["at"]) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


async def test_unsubscribe(
    service: GroupService, session: MagicMock, calls: SimpleNamespace
) -> None:
    assert await service.unsubscribe(ACTOR, "Anime") is calls.get_group.return_value

    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.delete_group_subscription.assert_awaited_once_with(session, user_id=7, group_id=3)
    session.commit.assert_awaited_once()


async def test_set_listing_default(
    service: GroupService, session: MagicMock, calls: SimpleNamespace
) -> None:
    order = MagicMock()
    order.attach_mock(calls.set_group_listing_default, "set_group_listing_default")
    order.attach_mock(session.commit, "commit")
    view = ListingView(PostSort.NEW, ListingPeriod.WEEK)

    group = await service.set_listing_default(ACTOR, "Anime", view)

    assert group is calls.get_group.return_value
    calls.get_group.assert_awaited_once_with(session, "Anime")
    assert order.mock_calls == [
        call.set_group_listing_default(session, user_id=7, group_id=3, view=view),
        call.commit(),
    ]


async def test_clear_listing_default(
    service: GroupService, session: MagicMock, calls: SimpleNamespace
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_group_listing_default, "delete_group_listing_default")
    order.attach_mock(session.commit, "commit")

    assert await service.clear_listing_default(ACTOR, "Anime") is calls.get_group.return_value

    calls.get_group.assert_awaited_once_with(session, "Anime")
    assert order.mock_calls == [
        call.delete_group_listing_default(session, user_id=7, group_id=3),
        call.commit(),
    ]


@pytest.mark.parametrize(
    "operation",
    [
        GroupService.subscribe,
        GroupService.unsubscribe,
        _set_listing_default,
        GroupService.clear_listing_default,
    ],
)
async def test_unknown_group(
    service: GroupService, session: MagicMock, calls: SimpleNamespace, operation: Operation
) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await operation(service, ACTOR, "manga")

    assert raised.value.path == "manga"
    calls.add_group_subscription.assert_not_awaited()
    calls.delete_group_subscription.assert_not_awaited()
    calls.set_group_listing_default.assert_not_awaited()
    calls.delete_group_listing_default.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_subscribed_paths(
    service: GroupService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.list_subscribed_group_paths.return_value = {"anime", "anime.episodes"}

    assert await service.subscribed_paths(ACTOR) == frozenset({"anime", "anime.episodes"})

    calls.list_subscribed_group_paths.assert_awaited_once_with(session, user_id=7)


async def test_subscribed_paths_logged_out(service: GroupService, calls: SimpleNamespace) -> None:
    assert await service.subscribed_paths(None) == frozenset()

    calls.list_subscribed_group_paths.assert_not_awaited()


@pytest.mark.parametrize(
    ("viewer", "expected"),
    [
        (make_viewer(Grant.POST_MOVE), ["anime", "manga"]),
        (
            make_viewer(Grant.POST_MOVE, Grant.POST_RESTRICTED),
            ["anime", "manga", "meta.announcements"],
        ),
    ],
)
async def test_move_targets(
    service: GroupService,
    session: MagicMock,
    calls: SimpleNamespace,
    viewer: Viewer,
    expected: list[str],
) -> None:
    calls.list_groups.return_value = [
        Group(id=3, path="anime"),
        Group(id=4, path="manga"),
        Group(id=5, path="meta.announcements", restricted=True),
    ]

    assert await service.move_targets(viewer) == expected

    calls.list_groups.assert_awaited_once_with(session)
