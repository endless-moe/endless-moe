from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.users import UserNotFound
from endless_moe.models import Group, Post, User
from endless_moe.services import posts as post_service_module
from endless_moe.services.posts import (
    POSTS_PER_PAGE,
    NotPostAuthor,
    PostEditInvalid,
    PostService,
    SubmissionInvalid,
    title_locked,
)

USER = User(id=7, username="MyUser")
LIMIT_KEY = rate_limit_key("post", "7")

_PATCHED = (
    "add_post_edit",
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
    """The functions `PostService` calls, each replaced by an autospecced mock."""

    add_post_edit: MagicMock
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
    mocks = {name: create_autospec(getattr(post_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(post_service_module, name, mock)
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
def service(session: MagicMock, redis: MagicMock, settings: Settings) -> PostService:
    return PostService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _submit(
    service: PostService,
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
    service: PostService, session: MagicMock, calls: Calls, group: Group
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
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    await _submit(service, link="  ", text=" \r\n ", tags="\r\n")

    calls.create_post.assert_awaited_once_with(
        session, group=group, user=USER, title="Title", link=None, text=None, tags=[]
    )


async def test_submit_commits_then_counts(
    service: PostService, session: MagicMock, calls: Calls, redis: MagicMock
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
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title", text="one\ntwo")

    post = await _submit(service, text="one\ntwo")

    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("one\ntwo", "post-abc123", {"anime"})
    assert post.text_html == "<p>html</p>"


async def test_submit_without_text_skips_render(service: PostService, calls: Calls) -> None:
    post = await _submit(service)

    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert post.text_html is None


async def test_submit_under_limit_allowed(
    service: PostService, calls: Calls, settings: Settings
) -> None:
    calls.attempt_count.return_value = settings.post_user_limit - 1

    await _submit(service)

    calls.create_post.assert_awaited_once()


async def test_submit_at_limit_refused_before_checking(
    service: PostService, session: MagicMock, calls: Calls, settings: Settings, redis: MagicMock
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
    service: PostService, session: MagicMock, calls: Calls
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


async def test_submit_refused_values_normalized(service: PostService, calls: Calls) -> None:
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


async def test_front_page(service: PostService, session: MagicMock, calls: Calls) -> None:
    assert await service.front_page("p2") is calls.list_posts.return_value
    calls.list_posts.assert_awaited_once_with(session, limit=POSTS_PER_PAGE, after="p2")


async def test_group_page(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    assert await service.group_page("Anime", None) == (group, calls.list_posts.return_value)
    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.list_posts.assert_awaited_once_with(
        session, limit=POSTS_PER_PAGE, group=group, after=None
    )


async def test_group_page_unknown(service: PostService, calls: Calls) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound):
        await service.group_page("nope", None)

    calls.list_posts.assert_not_awaited()


async def test_user_page(service: PostService, session: MagicMock, calls: Calls) -> None:
    assert await service.user_page("myuser", "p2") == (USER, calls.list_posts.return_value)
    calls.get_user_by_username.assert_awaited_once_with(session, "myuser")
    calls.list_posts.assert_awaited_once_with(session, limit=POSTS_PER_PAGE, user=USER, after="p2")


async def test_user_page_unknown(service: PostService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.user_page("nobody", None)

    calls.list_posts.assert_not_awaited()


async def test_post(service: PostService, session: MagicMock, calls: Calls) -> None:
    assert await service.post("abc123") is None
    calls.get_post.assert_awaited_once_with(session, "abc123")


async def test_groups(service: PostService, session: MagicMock, calls: Calls) -> None:
    assert await service.groups() == calls.list_groups.return_value
    calls.list_groups.assert_awaited_once_with(session)


DELETED_AT = datetime(2026, 10, 20, tzinfo=UTC)


async def test_delete_post(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = Post(id=3, slug="abc12", user_id=USER.id, group=group)
    calls.get_post.return_value = post

    assert await service.delete_post(user=USER, slug="ABC12") is post

    calls.get_post.assert_awaited_once_with(session, "ABC12")
    assert post.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_post_unknown(service: PostService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await service.delete_post(user=USER, slug="gone1")

    session.commit.assert_not_awaited()


async def test_delete_post_not_author(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    post = Post(id=3, slug="abc12", user_id=8)
    calls.get_post.return_value = post

    with pytest.raises(NotPostAuthor):
        await service.delete_post(user=USER, slug="abc12")

    assert post.deleted_at is None
    session.commit.assert_not_awaited()


async def test_delete_post_already_deleted_is_noop(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    post = Post(id=3, slug="abc12", user_id=USER.id, deleted_at=DELETED_AT)
    calls.get_post.return_value = post

    assert await service.delete_post(user=USER, slug="abc12") is post

    assert post.deleted_at == DELETED_AT
    session.commit.assert_not_awaited()


AFTER_GRACE = timedelta(hours=1)
IN_GRACE = timedelta(minutes=1)
TITLE_LOCKED = "Titles can only be changed in the first 5 minutes."


@pytest.mark.parametrize(
    ("grace", "message"),
    [
        (timedelta(minutes=5), TITLE_LOCKED),
        (timedelta(minutes=1), "Titles can only be changed in the first 1 minute."),
        (timedelta(seconds=90), "Titles can only be changed in the first 90 seconds."),
        (timedelta(seconds=1), "Titles can only be changed in the first 1 second."),
    ],
)
def test_title_locked(grace: timedelta, message: str) -> None:
    assert title_locked(grace) == message


def _own_post(
    group: Group, *, age: timedelta, link: str | None = None, text: str | None = "old words"
) -> Post:
    return Post(
        id=3,
        slug="abc12",
        user_id=USER.id,
        group=group,
        title="Old title",
        link=link,
        text=text,
        text_html="<p>stored</p>",
        tags=["spoilers"],
        created_at=datetime.now(UTC) - age,
    )


async def _edit_post(
    service: PostService,
    *,
    title: str | None = "Old title",
    text: str = "new words",
    tags: str = "spoilers",
) -> Post:
    return await service.edit_post(user=USER, slug="ABC12", title=title, text=text, tags=tags)


async def test_edit_post_text_after_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post
    # the text the post held when the version was saved
    saved: list[str | None] = []
    calls.add_post_edit.side_effect = lambda *_, **__: saved.append(post.text)
    order = MagicMock()
    order.attach_mock(calls.add_post_edit, "add_post_edit")
    order.attach_mock(session.commit, "commit")

    assert await _edit_post(service) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert saved == ["old words"]
    assert post.edited_at is not None
    assert abs(datetime.now(UTC) - post.edited_at) < timedelta(minutes=1)
    assert order.mock_calls == [
        call.add_post_edit(session, post, at=post.edited_at),
        call.commit(),
    ]
    assert post.text == "new words"
    calls.render_markdown.assert_called_once_with("new words", "post-abc12", {"anime"})
    assert post.text_html == "<p>html</p>"


async def test_edit_post_text_in_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service)

    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    assert post.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_edit_post_tags_only_after_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, text="old words", tags="Frieren")

    calls.add_post_edit.assert_called_once()
    assert post.edited_at is None
    assert post.tags == ["frieren"]
    assert post.text_html == "<p>stored</p>"
    calls.render_markdown.assert_not_called()
    session.commit.assert_awaited_once_with()


async def test_edit_post_title_in_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, title="  New title ", text="old words")

    assert post.title == "New title"
    assert post.url_path == "/~anime/abc12/new_title"
    assert post.edited_at is None
    calls.add_post_edit.assert_not_called()
    session.commit.assert_awaited_once_with()


async def test_edit_post_title_after_window(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title="New title", text="typed\r\n", tags="Frieren")

    assert caught.value.post is post
    assert caught.value.errors == {"title": TITLE_LOCKED}
    assert caught.value.values == {"title": "New title", "text": "typed", "tags": "frieren"}
    assert post.title == "Old title"
    calls.add_post_edit.assert_not_called()
    session.commit.assert_not_awaited()


async def test_edit_post_uses_configured_grace(
    session: MagicMock, redis: MagicMock, calls: Calls, group: Group
) -> None:
    service = PostService(
        cast(AsyncSession, session),
        cast(Redis, redis),
        Settings(database_url="", redis_url="", edit_grace_seconds=30),
    )
    calls.get_post.return_value = _own_post(group, age=IN_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title="New title")

    assert caught.value.errors == {"title": "Titles can only be changed in the first 30 seconds."}


async def test_edit_post_title_after_window_replaces_blank_error(
    service: PostService, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _own_post(group, age=AFTER_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title=" ")

    assert caught.value.errors == {"title": TITLE_LOCKED}


async def test_edit_post_blank_title_in_grace(
    service: PostService, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _own_post(group, age=IN_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title=" ")

    assert set(caught.value.errors) == {"title"}
    assert caught.value.errors["title"] != TITLE_LOCKED


async def test_edit_post_title_none_keeps_title(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, title=None)

    assert post.title == "Old title"
    assert post.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_edit_post_clear_text(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE, link="https://example.com/")
    calls.get_post.return_value = post
    saved: list[str | None] = []
    calls.add_post_edit.side_effect = lambda *_, **__: saved.append(post.text)

    await _edit_post(service, text=" \n")

    assert saved == ["old words"]
    assert post.text is None
    assert post.text_html is None
    assert post.edited_at is not None
    calls.render_markdown.assert_not_called()
    session.commit.assert_awaited_once_with()


async def test_edit_post_noop(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    assert (
        await _edit_post(service, title=" Old title", text="old words\r\n", tags="Spoilers") is post
    )

    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    session.commit.assert_not_awaited()


async def test_edit_post_invalid_tags(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _own_post(group, age=AFTER_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="\n".join(f"tag {n}" for n in range(11)))

    assert set(caught.value.errors) == {"tags"}
    session.commit.assert_not_awaited()


async def test_edit_post_unknown(service: PostService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await _edit_post(service)

    session.commit.assert_not_awaited()


async def test_edit_post_not_author(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.user_id = 8
    calls.get_post.return_value = post

    with pytest.raises(NotPostAuthor):
        await _edit_post(service)

    assert post.text == "old words"
    session.commit.assert_not_awaited()


async def test_edit_post_deleted(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    calls.get_post.return_value = post

    with pytest.raises(PostNotFound) as caught:
        await _edit_post(service)

    assert caught.value.slug == "ABC12"
    assert post.text == "old words"
    session.commit.assert_not_awaited()


async def test_edit_post_deleted_not_author(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.user_id = 8
    post.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    calls.get_post.return_value = post

    # not found for everyone, not a refusal that confirms it exists
    with pytest.raises(PostNotFound):
        await _edit_post(service)

    session.commit.assert_not_awaited()


async def test_delete_post_deleted_not_author(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    post = Post(id=3, slug="abc12", user_id=8, deleted_at=deleted_at)
    calls.get_post.return_value = post

    # not found, not a refusal that confirms it exists
    with pytest.raises(PostNotFound) as caught:
        await service.delete_post(user=USER, slug="ABC12")

    assert caught.value.slug == "ABC12"
    assert post.deleted_at == deleted_at
    session.commit.assert_not_awaited()


DELETED_AT_SOURCE = datetime(2026, 10, 20, tzinfo=UTC)


async def test_post_source(service: PostService, session: MagicMock, calls: Calls) -> None:
    post = Post(id=3, slug="abc12", title="Title", text="**hi**")
    calls.get_post.return_value = post

    assert await service.post_source("ABC12", viewer_is_admin=False) == (post, "**hi**")
    calls.get_post.assert_awaited_once_with(session, "ABC12")


@pytest.mark.parametrize(
    ("viewer_is_admin", "deleted", "title", "text", "visible"),
    [
        (False, True, "Title", "body", False),
        (True, True, "Title", "body", True),
        # purged
        (True, True, None, None, False),
        # a link post without text
        (False, False, "Title", None, False),
        (True, False, "Title", None, False),
        (True, False, "Title", "body", True),
    ],
)
async def test_post_source_hidden(
    service: PostService,
    calls: Calls,
    viewer_is_admin: bool,
    deleted: bool,
    title: str | None,
    text: str | None,
    visible: bool,
) -> None:
    calls.get_post.return_value = Post(
        id=3,
        slug="abc12",
        title=title,
        text=text,
        deleted_at=DELETED_AT_SOURCE if deleted else None,
    )

    if visible:
        assert (await service.post_source("abc12", viewer_is_admin=viewer_is_admin))[1] == "body"
    else:
        with pytest.raises(PostNotFound) as caught:
            await service.post_source("abc12", viewer_is_admin=viewer_is_admin)
        assert caught.value.slug == "abc12"


async def test_post_source_unknown(service: PostService, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await service.post_source("gone1", viewer_is_admin=True)
