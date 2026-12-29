from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from redis.asyncio import Redis

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import tag_suggestions as tag_suggestions_module
from endless_moe.services.tag_suggestions import (
    SUGGESTION_LIMIT,
    SUGGESTION_RATE_WINDOW,
    TagSuggestService,
)
from tests.unit.builders import make_listed_tag, make_viewer
from tests.unit.mocks import patch_calls

MEMBER = make_viewer()
TAGGER = make_viewer(Grant.EDIT_TAGS)
LIMIT_KEY = rate_limit_key("tag_suggest", "7")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        tag_suggestions_module,
        "attempt_count",
        "count_attempt",
        "retry_after",
        "list_listed_tags",
        "list_subtags_in_use",
    )
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(seconds=30)
    calls.list_listed_tags.return_value = [
        make_listed_tag(path="ask"),
        make_listed_tag(path="ama", mod_only=True, any_subtag=True),
        make_listed_tag(path="old", any_subtag=True, retired_at=datetime(2026, 12, 1, tzinfo=UTC)),
        make_listed_tag(path="series", any_subtag=True),
        make_listed_tag(path="video", any_subtag=True),
        make_listed_tag(path="video.amv"),
        make_listed_tag(path="video.mod", mod_only=True),
        make_listed_tag(path="video.old", retired_at=datetime(2026, 12, 1, tzinfo=UTC)),
    ]
    calls.list_subtags_in_use.return_value = ["frieren"]
    return calls


@pytest.fixture
def service(session: MagicMock, redis: Redis) -> TagSuggestService:
    return TagSuggestService(session, redis, Settings(database_url="", redis_url=""))


def test_constants() -> None:
    assert SUGGESTION_LIMIT == 8
    assert timedelta(minutes=1) == SUGGESTION_RATE_WINDOW
    assert Settings(database_url="", redis_url="").tag_suggest_user_limit == 120


@pytest.mark.parametrize(
    ("viewer", "q", "parent", "text", "exclude", "max_length", "tags"),
    [
        (MEMBER, "Series. Fri", "series", "fri", [], 193, ["series.frieren"]),
        (MEMBER, "series.", "series", "", [], 193, ["series.frieren"]),
        (MEMBER, "series.a.b", "series", "a.b", [], 193, ["series.frieren"]),
        (MEMBER, "series.fri\nseries.other", "series", "fri", [], 193, ["series.frieren"]),
        (MEMBER, "spoilers.fri", "series", "fri", [], 192, ["spoiler.frieren"]),
        (MEMBER, "nsfw.", "series", "", [], 195, ["nsfw.frieren"]),
        (TAGGER, "ama.x", "ama", "x", [], 196, ["ama.frieren"]),
        (MEMBER, "video.x", "video", "x", ["video.mod", "video.old"], 194, ["video.frieren"]),
        (TAGGER, "video.x", "video", "x", ["video.old"], 194, ["video.frieren"]),
    ],
)
async def test_suggest(
    service: TagSuggestService,
    session: MagicMock,
    redis: Redis,
    calls: SimpleNamespace,
    viewer: Viewer,
    q: str,
    parent: str,
    text: str,
    exclude: list[str],
    max_length: int,
    tags: list[str],
) -> None:
    assert await service.suggest(viewer=viewer, q=q) == tags

    calls.list_subtags_in_use.assert_awaited_once_with(
        session, parent=parent, text=text, exclude=exclude, max_length=max_length, limit=8
    )
    calls.attempt_count.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.count_attempt.assert_awaited_once_with(redis, LIMIT_KEY, window=SUGGESTION_RATE_WINDOW)


@pytest.mark.parametrize(
    ("viewer", "q"),
    [
        (MEMBER, "ama.x"),
        (MEMBER, "old.x"),
        (TAGGER, "old.x"),
        (MEMBER, "ask.x"),
        (MEMBER, "foo.x"),
        (MEMBER, "series"),
        (MEMBER, "spoiler"),
        (MEMBER, ""),
        (MEMBER, "series." + "x" * 194),
    ],
)
async def test_suggest_empty(
    service: TagSuggestService, calls: SimpleNamespace, viewer: Viewer, q: str
) -> None:
    assert await service.suggest(viewer=viewer, q=q) == []

    calls.list_subtags_in_use.assert_not_awaited()
    calls.count_attempt.assert_awaited_once()


async def test_suggest_at_limit(
    service: TagSuggestService, redis: Redis, calls: SimpleNamespace
) -> None:
    calls.attempt_count.return_value = 120

    with pytest.raises(RateLimited) as caught:
        await service.suggest(viewer=MEMBER, q="series.")

    assert caught.value.retry_after == timedelta(seconds=30)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.count_attempt.assert_not_awaited()
    calls.list_subtags_in_use.assert_not_awaited()
