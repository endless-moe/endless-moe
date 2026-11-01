from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.models import Group, Post, User
from endless_moe.services import posting as posting_module
from endless_moe.services.groups import GroupNotFound
from endless_moe.services.posting import (
    POSTS_PER_PAGE,
    NotPostAuthor,
    PostingService,
    SubmissionInvalid,
)
from endless_moe.services.posts import PostNotFound, PostPage
from endless_moe.services.rate_limits import RateLimited, rate_limit_key
from endless_moe.services.users import UserNotFound

USER = User(id=7, username="MyUser")
LIMIT_KEY = rate_limit_key("post", "7")

_PATCHED = (
    "get_group",
    "list_groups",
    "list_group_paths",
    "create_post",
    "get_post",
    "list_posts",
    "get_user_by_username",
    "attempt_count",
    "count_attempt",
    "retry_after",
    "render_markdown",
)


@dataclass
class Calls:
    """The functions `PostingService` calls, each replaced by an autospecced mock."""

    get_group: MagicMock
    list_groups: MagicMock
    list_group_paths: MagicMock
    create_post: MagicMock
    get_post: MagicMock
    list_posts: MagicMock
    get_user_by_username: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock
    render_markdown: MagicMock


@pytest.fixture
def group() -> Group:
    return Group(id=1, path="anime")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, group: Group) -> Calls:
    mocks = {name: create_autospec(getattr(posting_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(posting_module, name, mock)
    calls = Calls(**mocks)
    calls.get_group.return_value = group
    calls.list_groups.return_value = [group]
    calls.list_group_paths.return_value = {"anime"}
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title")
    calls.get_post.return_value = None
    calls.list_posts.return_value = PostPage([], None)
    calls.get_user_by_username.return_value = USER
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.render_markdown.return_value = "<p>html</p>"
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked rate limit functions
    return MagicMock(spec=Redis)


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="", redis_url="")


@pytest.fixture
def service(session: MagicMock, redis: MagicMock, settings: Settings) -> PostingService:
    return PostingService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _submit(
    service: PostingService,
    *,
    group_path: str = "anime",
    title: str = "Title",
    link: str = "",
    text: str = "",
    tags: str = "",
) -> Post:
    return await service.submit(
        user=USER, group_path=group_path, title=title, link=link, text=text, tags=tags
    )


async def test_submit_creates_normalized_post(
    service: PostingService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = await _submit(
        service,
        title="  Title  ",
        link="example.com/x",
        text="one\r\ntwo\r\n",
        tags="Spoilers\r\nFrieren",
    )

    assert post is calls.create_post.return_value
    calls.get_group.assert_awaited_once_with(session, "anime")
    calls.create_post.assert_awaited_once_with(
        session,
        group=group,
        user=USER,
        title="Title",
        link="https://example.com/x",
        text="one\ntwo",
        tags=["spoilers", "frieren"],
    )


async def test_submit_empty_optional_fields_are_none(
    service: PostingService, session: MagicMock, calls: Calls, group: Group
) -> None:
    await _submit(service, link="  ", text=" \r\n ", tags="\r\n")

    calls.create_post.assert_awaited_once_with(
        session, group=group, user=USER, title="Title", link=None, text=None, tags=[]
    )


async def test_submit_commits_then_counts(
    service: PostingService, session: MagicMock, calls: Calls, redis: MagicMock
) -> None:
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title", text="x")
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    await _submit(service, text="x")

    assert order.mock_calls == [
        call.render_markdown("x", "post-abc123", {"anime"}),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]


async def test_submit_stores_rendered_text(
    service: PostingService, session: MagicMock, calls: Calls
) -> None:
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title", text="one\ntwo")

    post = await _submit(service, text="one\ntwo")

    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("one\ntwo", "post-abc123", {"anime"})
    assert post.text_html == "<p>html</p>"


async def test_submit_without_text_skips_render(service: PostingService, calls: Calls) -> None:
    post = await _submit(service)

    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert post.text_html is None


async def test_submit_under_limit_allowed(
    service: PostingService, calls: Calls, settings: Settings
) -> None:
    calls.attempt_count.return_value = settings.post_user_limit - 1

    await _submit(service)

    calls.create_post.assert_awaited_once()


async def test_submit_at_limit_refused_before_checking(
    service: PostingService, session: MagicMock, calls: Calls, settings: Settings, redis: MagicMock
) -> None:
    calls.attempt_count.return_value = settings.post_user_limit

    with pytest.raises(RateLimited) as raised:
        await _submit(service, title="")

    assert raised.value.retry_after == timedelta(minutes=20)
    calls.attempt_count.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.get_group.assert_not_awaited()
    calls.create_post.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_collects_every_error(
    service: PostingService, session: MagicMock, calls: Calls
) -> None:
    calls.get_group.return_value = None

    with pytest.raises(SubmissionInvalid) as raised:
        await _submit(
            service,
            group_path="nope",
            title="   ",
            link="javascript:alert(1)",
            text="nul\x00",
            tags="\n".join(f"tag {n}" for n in range(11)),
        )

    assert set(raised.value.errors) == {"group", "title", "link", "text", "tags"}
    calls.create_post.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_refused_values_normalized(service: PostingService, calls: Calls) -> None:
    with pytest.raises(SubmissionInvalid) as raised:
        await _submit(
            service, title="  bad\x00title  ", link=" example.com ", text="a\r\nb", tags="A\r\nB"
        )

    assert raised.value.errors.keys() == {"title"}
    assert raised.value.values == {
        "group": "anime",
        "title": "bad\x00title",
        "link": "https://example.com/",
        "text": "a\nb",
        "tags": "a\nb",
    }


async def test_front_page(service: PostingService, session: MagicMock, calls: Calls) -> None:
    assert await service.front_page("p2") is calls.list_posts.return_value
    calls.list_posts.assert_awaited_once_with(session, limit=POSTS_PER_PAGE, after="p2")


async def test_group_page(
    service: PostingService, session: MagicMock, calls: Calls, group: Group
) -> None:
    assert await service.group_page("Anime", None) == (group, calls.list_posts.return_value)
    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.list_posts.assert_awaited_once_with(
        session, limit=POSTS_PER_PAGE, group=group, after=None
    )


async def test_group_page_unknown(service: PostingService, calls: Calls) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound):
        await service.group_page("nope", None)

    calls.list_posts.assert_not_awaited()


async def test_user_page(service: PostingService, session: MagicMock, calls: Calls) -> None:
    assert await service.user_page("myuser", "p2") == (USER, calls.list_posts.return_value)
    calls.get_user_by_username.assert_awaited_once_with(session, "myuser")
    calls.list_posts.assert_awaited_once_with(session, limit=POSTS_PER_PAGE, user=USER, after="p2")


async def test_user_page_unknown(service: PostingService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.user_page("nobody", None)

    calls.list_posts.assert_not_awaited()


async def test_post(service: PostingService, session: MagicMock, calls: Calls) -> None:
    assert await service.post("abc123") is None
    calls.get_post.assert_awaited_once_with(session, "abc123")


async def test_groups(service: PostingService, session: MagicMock, calls: Calls) -> None:
    assert await service.groups() == calls.list_groups.return_value
    calls.list_groups.assert_awaited_once_with(session)


DELETED_AT = datetime(2026, 10, 20, tzinfo=UTC)


async def test_delete_post(
    service: PostingService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = Post(id=3, slug="abc12", user_id=USER.id, group=group)
    calls.get_post.return_value = post

    assert await service.delete_post(user=USER, slug="ABC12") is post

    calls.get_post.assert_awaited_once_with(session, "ABC12")
    assert post.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_post_unknown(
    service: PostingService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await service.delete_post(user=USER, slug="gone1")

    session.commit.assert_not_awaited()


async def test_delete_post_not_author(
    service: PostingService, session: MagicMock, calls: Calls
) -> None:
    post = Post(id=3, slug="abc12", user_id=8)
    calls.get_post.return_value = post

    with pytest.raises(NotPostAuthor):
        await service.delete_post(user=USER, slug="abc12")

    assert post.deleted_at is None
    session.commit.assert_not_awaited()


async def test_delete_post_already_deleted_is_noop(
    service: PostingService, session: MagicMock, calls: Calls
) -> None:
    post = Post(id=3, slug="abc12", user_id=USER.id, deleted_at=DELETED_AT)
    calls.get_post.return_value = post

    assert await service.delete_post(user=USER, slug="abc12") is post

    assert post.deleted_at == DELETED_AT
    session.commit.assert_not_awaited()
