from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_preferences import set_user_theme as data_set_user_theme
from endless_moe.models.user_preferences import Theme
from endless_moe.models.viewer import Viewer
from endless_moe.services import preferences as preference_service_module
from endless_moe.services.preferences import PreferenceService

VIEWER = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)


async def test_set_theme(monkeypatch: pytest.MonkeyPatch, session: MagicMock) -> None:
    set_user_theme = create_autospec(data_set_user_theme)
    monkeypatch.setattr(preference_service_module, "set_user_theme", set_user_theme)
    order = MagicMock()
    order.attach_mock(set_user_theme, "set_user_theme")
    order.attach_mock(session.commit, "commit")

    await PreferenceService(cast(AsyncSession, session)).set_theme(VIEWER, Theme.LIGHT)

    assert order.mock_calls == [
        call.set_user_theme(session, user_id=7, theme=Theme.LIGHT),
        call.commit(),
    ]
