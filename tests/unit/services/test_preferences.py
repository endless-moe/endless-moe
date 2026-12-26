from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_preferences import set_user_preferences as data_set_user_preferences
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.models.viewer import Viewer
from endless_moe.services import preferences as preference_service_module
from endless_moe.services.preferences import PreferenceService

VIEWER = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)


@pytest.fixture
def set_user_preferences(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(data_set_user_preferences)
    monkeypatch.setattr(preference_service_module, "set_user_preferences", mock)
    return mock


def _order(set_user_preferences: MagicMock, session: MagicMock) -> MagicMock:
    order = MagicMock()
    order.attach_mock(set_user_preferences, "set_user_preferences")
    order.attach_mock(session.commit, "commit")
    return order


async def test_set_theme(set_user_preferences: MagicMock, session: MagicMock) -> None:
    order = _order(set_user_preferences, session)

    await PreferenceService(cast(AsyncSession, session)).set_theme(VIEWER, Theme.LIGHT)

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, theme="light"),
        call.commit(),
    ]


async def test_set_page_width(set_user_preferences: MagicMock, session: MagicMock) -> None:
    order = _order(set_user_preferences, session)

    await PreferenceService(cast(AsyncSession, session)).set_page_width(VIEWER, PageWidth.WIDE)

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, page_width="wide"),
        call.commit(),
    ]


async def test_set_account_preferences(set_user_preferences: MagicMock, session: MagicMock) -> None:
    order = _order(set_user_preferences, session)

    await PreferenceService(cast(AsyncSession, session)).set_account_preferences(
        VIEWER, collapse_old_comments=False
    )

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, collapse_old_comments=False),
        call.commit(),
    ]


async def test_set_account_preferences_home_view(
    set_user_preferences: MagicMock, session: MagicMock
) -> None:
    order = _order(set_user_preferences, session)

    await PreferenceService(cast(AsyncSession, session)).set_account_preferences(
        VIEWER, home_view=ListingView(PostSort.NEW, ListingPeriod.WEEK)
    )

    assert order.mock_calls == [
        call.set_user_preferences(session, user_id=7, home_sort="new", home_period="7d"),
        call.commit(),
    ]


async def test_set_account_preferences_nothing_given(
    set_user_preferences: MagicMock, session: MagicMock
) -> None:
    await PreferenceService(cast(AsyncSession, session)).set_account_preferences(
        VIEWER, collapse_old_comments=None, home_view=None
    )

    set_user_preferences.assert_not_called()
    session.commit.assert_not_awaited()
