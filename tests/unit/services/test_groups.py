from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, call, create_autospec

import pytest

from endless_moe.data.groups import GroupNotFound
from endless_moe.models import Group
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import groups as groups_module
from endless_moe.services.groups import GroupService

_PATCHED = (
    "get_group",
    "list_groups",
    "add_group_subscription",
    "delete_group_subscription",
    "list_subscribed_group_paths",
    "set_group_listing_default",
    "delete_group_listing_default",
)


@dataclass
class Calls:
    """The functions `GroupService` calls, each replaced by an autospecced mock."""

    get_group: MagicMock
    list_groups: MagicMock
    add_group_subscription: MagicMock
    delete_group_subscription: MagicMock
    list_subscribed_group_paths: MagicMock
    set_group_listing_default: MagicMock
    delete_group_listing_default: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(groups_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(groups_module, name, mock)
    calls = Calls(**mocks)
    calls.get_group.return_value = Group(id=3, path="anime")
    calls.add_group_subscription.return_value = None
    calls.delete_group_subscription.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> GroupService:
    return GroupService(session)


@pytest.fixture
def actor() -> Viewer:
    return Viewer(id=7, username="Reader", is_admin=False, grants=frozenset(), ban=None)


async def test_subscribe(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    assert await service.subscribe(actor, "Anime") is calls.get_group.return_value

    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.add_group_subscription.assert_awaited_once()
    assert calls.add_group_subscription.await_args is not None
    kwargs = calls.add_group_subscription.await_args.kwargs
    assert kwargs["user_id"] == 7
    assert kwargs["group_id"] == 3
    assert kwargs["at"].tzinfo is not None
    assert abs(datetime.now(UTC) - kwargs["at"]) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


async def test_subscribe_unknown(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await service.subscribe(actor, "manga")

    assert raised.value.path == "manga"
    calls.add_group_subscription.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_unsubscribe(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    assert await service.unsubscribe(actor, "Anime") is calls.get_group.return_value

    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.delete_group_subscription.assert_awaited_once_with(session, user_id=7, group_id=3)
    session.commit.assert_awaited_once()


async def test_unsubscribe_unknown(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await service.unsubscribe(actor, "manga")

    assert raised.value.path == "manga"
    calls.delete_group_subscription.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_set_listing_default(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    order = MagicMock()
    order.attach_mock(calls.set_group_listing_default, "set_group_listing_default")
    order.attach_mock(session.commit, "commit")
    view = ListingView(PostSort.NEW, ListingPeriod.WEEK)

    group = await service.set_listing_default(actor, "Anime", view)

    assert group is calls.get_group.return_value
    calls.get_group.assert_awaited_once_with(session, "Anime")
    assert order.mock_calls == [
        call.set_group_listing_default(session, user_id=7, group_id=3, view=view),
        call.commit(),
    ]


async def test_set_listing_default_unknown(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await service.set_listing_default(actor, "manga", ListingView())

    assert raised.value.path == "manga"
    calls.set_group_listing_default.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_clear_listing_default(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_group_listing_default, "delete_group_listing_default")
    order.attach_mock(session.commit, "commit")

    assert await service.clear_listing_default(actor, "Anime") is calls.get_group.return_value

    calls.get_group.assert_awaited_once_with(session, "Anime")
    assert order.mock_calls == [
        call.delete_group_listing_default(session, user_id=7, group_id=3),
        call.commit(),
    ]


async def test_clear_listing_default_unknown(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await service.clear_listing_default(actor, "manga")

    assert raised.value.path == "manga"
    calls.delete_group_listing_default.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_subscribed_paths(
    service: GroupService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.list_subscribed_group_paths.return_value = {"anime", "anime.episodes"}

    assert await service.subscribed_paths(actor) == frozenset({"anime", "anime.episodes"})

    calls.list_subscribed_group_paths.assert_awaited_once_with(session, user_id=7)


async def test_subscribed_paths_logged_out(service: GroupService, calls: Calls) -> None:
    assert await service.subscribed_paths(None) == frozenset()

    calls.list_subscribed_group_paths.assert_not_awaited()


@pytest.mark.parametrize(
    ("grants", "expected"),
    [
        ({Grant.POST_MOVE}, ["anime", "manga"]),
        ({Grant.POST_MOVE, Grant.POST_RESTRICTED}, ["anime", "manga", "meta.announcements"]),
    ],
)
async def test_move_targets(
    service: GroupService,
    session: MagicMock,
    calls: Calls,
    grants: set[Grant],
    expected: list[str],
) -> None:
    calls.list_groups.return_value = [
        Group(id=3, path="anime"),
        Group(id=4, path="manga"),
        Group(id=5, path="meta.announcements", restricted=True),
    ]
    holder = Viewer(id=9, username="Mod", is_admin=False, grants=frozenset(grants), ban=None)

    assert await service.move_targets(holder) == expected

    calls.list_groups.assert_awaited_once_with(session)
