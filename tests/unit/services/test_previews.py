from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.viewer import Viewer
from endless_moe.services import previews as previews_module
from endless_moe.services.previews import (
    PREVIEW_ID_PREFIX,
    PREVIEW_RATE_WINDOW,
    PreviewInvalid,
    PreviewService,
)

USER = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
LIMIT_KEY = rate_limit_key("preview", "7")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    names = ("attempt_count", "count_attempt", "retry_after", "list_group_paths", "render_markdown")
    mocks = {name: create_autospec(getattr(previews_module, name)) for name in names}
    for name, mock in mocks.items():
        monkeypatch.setattr(previews_module, name, mock)
    mocks["attempt_count"].return_value = 0
    mocks["count_attempt"].return_value = 1
    mocks["retry_after"].return_value = timedelta(seconds=30)
    mocks["list_group_paths"].return_value = {"anime"}
    mocks["render_markdown"].return_value = "<p>html</p>"
    return mocks


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked rate limit functions
    return MagicMock(spec=Redis)


@pytest.fixture
def service(session: MagicMock, redis: MagicMock) -> PreviewService:
    settings = Settings(database_url="", redis_url="")
    return PreviewService(cast(AsyncSession, session), cast(Redis, redis), settings)


def test_constants() -> None:
    assert PREVIEW_ID_PREFIX == "preview"
    assert timedelta(minutes=1) == PREVIEW_RATE_WINDOW
    assert Settings(database_url="", redis_url="").preview_user_limit == 60


async def test_form_preview_at_cap(service: PreviewService, calls: dict[str, MagicMock]) -> None:
    assert await service.form_preview("x" * TEXT_MAX_LENGTH) == "<p>html</p>"


async def test_preview(
    service: PreviewService, redis: MagicMock, calls: dict[str, MagicMock]
) -> None:
    assert await service.preview_markdown(viewer=USER, text="hi \r\n") == "<p>html</p>"

    calls["attempt_count"].assert_awaited_once_with(redis, LIMIT_KEY)
    calls["count_attempt"].assert_awaited_once_with(redis, LIMIT_KEY, window=PREVIEW_RATE_WINDOW)
    calls["render_markdown"].assert_called_once_with("hi", "preview", {"anime"})


async def test_preview_blank(service: PreviewService, calls: dict[str, MagicMock]) -> None:
    assert await service.preview_markdown(viewer=USER, text=" \r\n ") == ""

    calls["count_attempt"].assert_awaited_once()
    calls["render_markdown"].assert_not_called()


async def test_preview_too_long(service: PreviewService, calls: dict[str, MagicMock]) -> None:
    with pytest.raises(PreviewInvalid) as caught:
        await service.preview_markdown(viewer=USER, text="x" * (TEXT_MAX_LENGTH + 1))

    assert caught.value.message == f"Text may not exceed {TEXT_MAX_LENGTH} characters."
    calls["count_attempt"].assert_awaited_once()
    calls["render_markdown"].assert_not_called()


async def test_preview_at_limit(
    service: PreviewService, redis: MagicMock, calls: dict[str, MagicMock]
) -> None:
    calls["attempt_count"].return_value = 60

    with pytest.raises(RateLimited) as caught:
        await service.preview_markdown(viewer=USER, text="hi")

    assert caught.value.retry_after == timedelta(seconds=30)
    calls["retry_after"].assert_awaited_once_with(redis, LIMIT_KEY)
    calls["count_attempt"].assert_not_awaited()
    calls["render_markdown"].assert_not_called()


async def test_preview_matches_render(
    service: PreviewService, monkeypatch: pytest.MonkeyPatch, calls: dict[str, MagicMock]
) -> None:
    monkeypatch.setattr(previews_module, "render_markdown", render_markdown)
    text = "<script>x</script> ~anime **b** ||spoiler||"

    html = await service.preview_markdown(viewer=USER, text=text)

    assert html == render_markdown(text, "preview", {"anime"})
    assert "<script>" not in html


async def test_form_preview(service: PreviewService, calls: dict[str, MagicMock]) -> None:
    # not rate limited: renders at most once per refused submit
    assert await service.form_preview("**x**  \r\n") == "<p>html</p>"

    calls["render_markdown"].assert_called_once_with("**x**", "preview", {"anime"})
    calls["attempt_count"].assert_not_awaited()
    calls["count_attempt"].assert_not_awaited()


@pytest.mark.parametrize("text", ["", " \n", "x" * (TEXT_MAX_LENGTH + 1)])
async def test_form_preview_empty(
    service: PreviewService, calls: dict[str, MagicMock], text: str
) -> None:
    assert await service.form_preview(text) == ""
    calls["render_markdown"].assert_not_called()
