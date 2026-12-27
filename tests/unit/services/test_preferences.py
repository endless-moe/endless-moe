from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

import pytest

from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.services import preferences as preferences_module
from endless_moe.services.preferences import PreferenceService
from tests.unit.builders import make_viewer
from tests.unit.mocks import patch_calls

VIEWER = make_viewer(id=7)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    return patch_calls(monkeypatch, preferences_module, "set_user_preferences")


@pytest.fixture
def service(session: MagicMock) -> PreferenceService:
    return PreferenceService(session)


def _order(session: MagicMock, calls: SimpleNamespace) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.set_user_preferences, "set_user_preferences")
    order.attach_mock(session.commit, "commit")
    return order


async def test_set_theme(
    service: PreferenceService, session: MagicMock, calls: SimpleNamespace
) -> None:
    order = _order(session, calls)

    await service.set_theme(VIEWER, Theme.LIGHT)

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, theme="light"),
        call.commit(),
    ]


async def test_set_page_width(
    service: PreferenceService, session: MagicMock, calls: SimpleNamespace
) -> None:
    order = _order(session, calls)

    await service.set_page_width(VIEWER, PageWidth.WIDE)

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, page_width="wide"),
        call.commit(),
    ]


@pytest.mark.parametrize(
    ("given", "saved"),
    [
        ({"collapse_old_comments": False}, {"collapse_old_comments": False}),
        (
            {"home_view": ListingView(PostSort.NEW, ListingPeriod.WEEK)},
            {"home_sort": "new", "home_period": "7d"},
        ),
    ],
    ids=["collapse_old_comments", "home_view"],
)
async def test_set_account_preferences(
    service: PreferenceService,
    session: MagicMock,
    calls: SimpleNamespace,
    given: dict[str, Any],
    saved: dict[str, Any],
) -> None:
    order = _order(session, calls)

    await service.set_account_preferences(VIEWER, **given)

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, **saved),
        call.commit(),
    ]


async def test_set_account_preferences_nothing_given(
    service: PreferenceService, session: MagicMock, calls: SimpleNamespace
) -> None:
    await service.set_account_preferences(VIEWER, collapse_old_comments=None, home_view=None)

    calls.set_user_preferences.assert_not_called()
    session.commit.assert_not_awaited()
