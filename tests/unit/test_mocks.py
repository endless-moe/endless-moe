from unittest.mock import MagicMock, call

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.services import ignores
from endless_moe.services.posts import PostService
from tests.unit.mocks import patch_calls, reused_autospec


def test_reused_autospec_same_object() -> None:
    assert reused_autospec(PostService) is reused_autospec(PostService)


async def test_reused_autospec_clears_configuration() -> None:
    mock = reused_autospec(AsyncSession)
    mock.scalar.return_value = "async value"
    mock.scalar.side_effect = ["async effect"]
    mock.add.return_value = "sync value"
    mock.add.side_effect = ["sync effect"]
    assert await mock.scalar("statement") == "async effect"
    assert mock.add("row") == "sync effect"

    mock = reused_autospec(AsyncSession)

    assert mock.mock_calls == []
    mock.scalar.assert_not_awaited()
    mock.add.assert_not_called()
    assert mock.scalar.side_effect is None
    assert mock.add.side_effect is None
    assert await mock.scalar("statement") != "async value"
    assert mock.add("row") != "sync value"


async def test_reused_autospec_after_attach_mock() -> None:
    order = MagicMock()
    order.attach_mock(reused_autospec(AsyncSession).commit, "commit")

    session = reused_autospec(AsyncSession)
    await session.commit()

    assert session.mock_calls == [call.commit()]
    assert order.mock_calls == []


def test_reused_autospec_clears_assigned_attributes() -> None:
    mock = reused_autospec(AsyncSession)
    commit = mock.commit
    mock.info = {"x": 1}
    mock.commit = MagicMock()

    mock = reused_autospec(AsyncSession)

    assert mock.info != {"x": 1}
    assert mock.commit is commit


async def test_reused_autospec_checks_signatures() -> None:
    reused_autospec(AsyncSession)
    mock = reused_autospec(AsyncSession)

    with pytest.raises(TypeError):
        await mock.commit("too", "many")
    with pytest.raises(AttributeError):
        _ = mock.comit


async def test_patch_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    functions = vars(ignores)
    original = functions["get_post"]

    calls = patch_calls(monkeypatch, ignores, "get_post")

    assert functions["get_post"] is calls.get_post
    calls.get_post.return_value = None
    assert await calls.get_post(MagicMock(), "abc123") is None
    with pytest.raises(TypeError):
        await calls.get_post()
    monkeypatch.undo()
    assert functions["get_post"] is original
    with pytest.raises(AttributeError):
        patch_calls(monkeypatch, ignores, "get_psot")
