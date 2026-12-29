from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from redis.asyncio import Redis

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.services import previews as previews_module
from endless_moe.services.previews import (
    PREVIEW_ID_PREFIX,
    PREVIEW_RATE_WINDOW,
    PreviewInvalid,
    PreviewService,
)
from tests.unit.builders import make_viewer
from tests.unit.mocks import patch_calls

USER = make_viewer(id=7)
LIMIT_KEY = rate_limit_key("preview", "7")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        previews_module,
        "attempt_count",
        "count_attempt",
        "retry_after",
        "list_group_paths",
        "render_markdown",
    )
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(seconds=30)
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    return calls


@pytest.fixture
def service(session: MagicMock, redis: Redis) -> PreviewService:
    settings = Settings(database_url="", redis_url="")
    return PreviewService(session, redis, settings)


def test_constants() -> None:
    assert PREVIEW_ID_PREFIX == "preview"
    assert timedelta(minutes=1) == PREVIEW_RATE_WINDOW
    assert Settings(database_url="", redis_url="").preview_user_limit == 60


async def test_preview(service: PreviewService, redis: Redis, calls: SimpleNamespace) -> None:
    assert await service.preview_markdown(viewer=USER, text="hi \r\n") == "<p>html</p>"

    calls.attempt_count.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.count_attempt.assert_awaited_once_with(redis, LIMIT_KEY, window=PREVIEW_RATE_WINDOW)
    calls.render_markdown.assert_called_once_with("hi", "preview", {"anime"})


async def test_preview_blank(service: PreviewService, calls: SimpleNamespace) -> None:
    assert await service.preview_markdown(viewer=USER, text=" \r\n ") == ""

    calls.count_attempt.assert_awaited_once()
    calls.render_markdown.assert_not_called()


async def test_preview_too_long(service: PreviewService, calls: SimpleNamespace) -> None:
    with pytest.raises(PreviewInvalid) as caught:
        await service.preview_markdown(viewer=USER, text="x" * (TEXT_MAX_LENGTH + 1))

    assert caught.value.message == f"Text may not exceed {TEXT_MAX_LENGTH} characters."
    calls.count_attempt.assert_awaited_once()
    calls.render_markdown.assert_not_called()


async def test_preview_at_limit(
    service: PreviewService, redis: Redis, calls: SimpleNamespace
) -> None:
    calls.attempt_count.return_value = 60

    with pytest.raises(RateLimited) as caught:
        await service.preview_markdown(viewer=USER, text="hi")

    assert caught.value.retry_after == timedelta(seconds=30)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.count_attempt.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_preview_matches_render(
    service: PreviewService, monkeypatch: pytest.MonkeyPatch, calls: SimpleNamespace
) -> None:
    monkeypatch.setattr(previews_module, "render_markdown", render_markdown)
    text = "<script>x</script> ~anime **b** ||spoiler||"

    html = await service.preview_markdown(viewer=USER, text=text)

    assert html == render_markdown(text, "preview", {"anime"})
    assert "<script>" not in html


@pytest.mark.parametrize(
    ("text", "normalized"),
    [("**x**  \r\n", "**x**"), ("x" * TEXT_MAX_LENGTH, "x" * TEXT_MAX_LENGTH)],
    ids=["short", "at_cap"],
)
async def test_form_preview(
    service: PreviewService, calls: SimpleNamespace, text: str, normalized: str
) -> None:
    # not rate limited because it renders at most once per submit
    assert await service.form_preview(text) == "<p>html</p>"

    calls.render_markdown.assert_called_once_with(normalized, "preview", {"anime"})
    calls.attempt_count.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


@pytest.mark.parametrize("text", ["", " \n", "x" * (TEXT_MAX_LENGTH + 1)])
async def test_form_preview_empty(
    service: PreviewService, calls: SimpleNamespace, text: str
) -> None:
    assert await service.form_preview(text) == ""
    calls.render_markdown.assert_not_called()
