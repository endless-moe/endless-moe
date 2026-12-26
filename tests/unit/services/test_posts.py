from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.comments import UserCommentPage
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage, UserPostPage
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.user_activity import UserItemPage
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.models import (
    Comment,
    Group,
    ModActionEntry,
    Post,
    PostLogEntry,
    User,
)
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan
from endless_moe.services import posts as post_service_module
from endless_moe.services.posts import (
    POSTS_PER_PAGE,
    GroupListing,
    NotPostAuthor,
    PostEditInvalid,
    PostingRestricted,
    PostService,
    SubmissionInvalid,
    UserPage,
    title_locked,
)

USER = User(id=7, username="MyUser")
VIEWER = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)


def _holder(*grants: Grant, user_id: int = 9, is_admin: bool = False) -> Viewer:
    user = Viewer(
        id=user_id, username="Helper", is_admin=is_admin, grants=frozenset(grants), ban=None
    )
    return user


def _banned() -> Viewer:
    user = Viewer(
        id=USER.id,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=ViewerBan(id=1, expires_at=None),
    )
    return user


LIMIT_KEY = rate_limit_key("post", "7")

_PATCHED = (
    "add_post_edit",
    "get_group",
    "get_group_listing_default",
    "group_has_subgroups",
    "list_groups",
    "list_group_paths",
    "list_subscribed_group_ids",
    "list_subtree_group_ids",
    "create_post",
    "get_post",
    "list_posts",
    "list_user_posts",
    "list_user_comments",
    "list_user_items",
    "get_user_by_username",
    "attempt_count",
    "count_attempt",
    "retry_after",
    "render_markdown",
    "plain_excerpt",
    "record_post_log_entry",
    "record_post_visit",
    "get_previous_post_visit",
    "count_new_comments",
    "record_mod_action",
    "record_audit_event",
    "close_open_reports",
    "notify_post",
    "sync_post_mentions",
)


@dataclass
class Calls:
    """The functions `PostService` calls, each replaced by an autospecced mock."""

    add_post_edit: MagicMock
    get_group: MagicMock
    get_group_listing_default: MagicMock
    group_has_subgroups: MagicMock
    list_groups: MagicMock
    list_group_paths: MagicMock
    list_subscribed_group_ids: MagicMock
    list_subtree_group_ids: MagicMock
    create_post: MagicMock
    get_post: MagicMock
    list_posts: MagicMock
    list_user_posts: MagicMock
    list_user_comments: MagicMock
    list_user_items: MagicMock
    get_user_by_username: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock
    render_markdown: MagicMock
    plain_excerpt: MagicMock
    record_post_log_entry: MagicMock
    record_post_visit: MagicMock
    get_previous_post_visit: MagicMock
    count_new_comments: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock
    close_open_reports: MagicMock
    notify_post: MagicMock
    sync_post_mentions: MagicMock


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
    calls.get_group_listing_default.return_value = None
    calls.list_groups.return_value = [group]
    calls.list_group_paths.return_value = {"anime"}
    calls.group_has_subgroups.return_value = False
    calls.list_subscribed_group_ids.return_value = {1, 4}
    calls.list_subtree_group_ids.return_value = [1, 2]
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title")
    calls.get_post.return_value = None
    calls.list_posts.return_value = PostPage([], None)
    calls.list_user_posts.return_value = UserPostPage([], None)
    calls.list_user_comments.return_value = UserCommentPage([], None)
    calls.list_user_items.return_value = UserItemPage([], None)
    calls.count_new_comments.return_value = {}
    calls.get_user_by_username.return_value = USER
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.render_markdown.return_value = "<p>html</p>"
    calls.plain_excerpt.return_value = "excerpt"
    calls.record_post_log_entry.side_effect = [PostLogEntry(id=21), PostLogEntry(id=22)]
    calls.record_mod_action.side_effect = [ModActionEntry(id=31), ModActionEntry(id=32)]
    calls.record_audit_event.return_value = None
    calls.close_open_reports.return_value = 0
    calls.notify_post.return_value = None
    calls.sync_post_mentions.return_value = None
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


async def test_submit_group(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    assert await service.submit_group(VIEWER, "Anime") is group
    calls.get_group.assert_awaited_once_with(session, "Anime")


async def test_submit_group_banned(service: PostService, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.submit_group(_banned(), "anime")

    calls.get_group.assert_not_called()


async def test_submit_group_unknown(service: PostService, calls: Calls) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await service.submit_group(VIEWER, "nope")

    assert raised.value.path == "nope"


async def test_submit_group_restricted(service: PostService, calls: Calls, group: Group) -> None:
    group.restricted = True

    with pytest.raises(PostingRestricted) as raised:
        await service.submit_group(VIEWER, "Anime")

    assert raised.value.path == "anime"


async def _submit(
    service: PostService,
    *,
    actor: Viewer = VIEWER,
    group_path: str = "anime",
    title: str = "Title",
    link: str = "",
    text: str = "",
    tags: str = "",
) -> Post:
    return await service.submit(
        actor=actor, group_path=group_path, title=title, link=link, text=text, tags=tags
    )


async def test_submit_creates_normalized_post(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = await _submit(
        service,
        title="  Title  ",
        link="example.com/x",
        text="one\r\ntwo\r\n",
        tags="Spoiler\r\nFrieren",
    )

    assert post is calls.create_post.return_value
    calls.get_group.assert_awaited_once_with(session, "anime")
    calls.create_post.assert_awaited_once_with(
        session,
        group=group,
        user_id=7,
        title="Title",
        link="https://example.com/x",
        text="one\ntwo",
        tags=["spoiler", "frieren"],
    )


async def test_submit_banned(service: PostService, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.submit(
            actor=_banned(), group_path="anime", title="Title", link="", text="", tags=""
        )

    calls.attempt_count.assert_not_called()
    calls.create_post.assert_not_called()


async def test_submit_empty_optional_fields_are_none(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    await _submit(service, link="  ", text=" \r\n ", tags="\r\n")

    calls.create_post.assert_awaited_once_with(
        session, group=group, user_id=7, title="Title", link=None, text=None, tags=[]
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


async def test_submit_notifies_before_commit(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title", text="x")
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.notify_post, "notify_post")
    order.attach_mock(session.commit, "commit")

    post = await _submit(service, text="x")

    assert [c[0] for c in order.mock_calls] == ["render_markdown", "notify_post", "commit"]
    calls.notify_post.assert_awaited_once_with(session, post=post)


async def test_submit_post_without_text_skips_notify(service: PostService, calls: Calls) -> None:
    await _submit(service)

    calls.notify_post.assert_not_awaited()


async def test_submit_stores_rendered_text(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    calls.create_post.return_value = Post(id=3, slug="abc123", title="Title", text="one\ntwo")

    post = await _submit(service, text="one\ntwo")

    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("one\ntwo", "post-abc123", {"anime"})
    assert post.text_html == "<p>html</p>"
    calls.plain_excerpt.assert_called_once_with("<p>html</p>")
    assert post.excerpt == "excerpt"


async def test_submit_without_text_skips_render(service: PostService, calls: Calls) -> None:
    post = await _submit(service)

    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert post.text_html is None
    calls.plain_excerpt.assert_not_called()
    assert post.excerpt is None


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
    calls.create_post.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_restricted_refused_before_limit(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    group.restricted = True

    with pytest.raises(PostingRestricted):
        await _submit(service, title="")

    calls.attempt_count.assert_not_called()
    calls.create_post.assert_not_called()
    session.commit.assert_not_awaited()


async def test_submit_restricted_with_grant(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    group.restricted = True

    post = await _submit(service, actor=_holder(Grant.POST_RESTRICTED))

    assert post is calls.create_post.return_value
    assert calls.create_post.await_args.kwargs["group"] is group
    session.commit.assert_awaited_once()


async def test_submit_unknown_group(service: PostService, calls: Calls) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound):
        await _submit(service, group_path="nope", title="")

    calls.attempt_count.assert_not_called()
    calls.create_post.assert_not_called()


async def test_submit_collects_every_error(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(SubmissionInvalid) as raised:
        await _submit(
            service,
            title="   ",
            link="javascript:alert(1)",
            text="nul\x00",
            tags="\n".join(f"tag {n}" for n in range(11)),
        )

    assert set(raised.value.errors) == {"title", "link", "text", "tags"}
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
        "title": "bad\x00title",
        "link": "https://example.com/",
        "text": "a\nb",
        "tags": "a\nb",
    }


NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    clock = create_autospec(datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(post_service_module, "datetime", clock)
    return NOW


async def test_front_page_passes_sort_and_since(
    service: PostService, session: MagicMock, calls: Calls, frozen_now: datetime
) -> None:
    page = await service.front_page("p2", None, PostSort.COMMENTS, ListingPeriod.THREE_DAYS, None)

    assert page is calls.list_posts.return_value
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=None,
        after="p2",
        before=None,
        sort=PostSort.COMMENTS,
        since=frozen_now - timedelta(days=3),
        ignored_by=None,
    )
    calls.count_new_comments.assert_not_awaited()
    calls.list_subscribed_group_ids.assert_not_awaited()


async def test_front_page_all_time_no_since(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    await service.front_page(None, "p9", PostSort.NEW, ListingPeriod.ALL, None)

    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=None,
        after=None,
        before="p9",
        sort=PostSort.NEW,
        since=None,
        ignored_by=None,
    )
    calls.list_subscribed_group_ids.assert_not_awaited()


async def test_group_page_passes_sort_and_since(
    service: PostService, session: MagicMock, calls: Calls, group: Group, frozen_now: datetime
) -> None:
    result = await service.group_page(
        "Anime",
        None,
        "p9",
        ListingView(PostSort.OLD, ListingPeriod.WEEK),
        None,
        all_subgroups=False,
    )

    assert result == GroupListing(
        group,
        calls.list_posts.return_value,
        has_subgroups=False,
        view=ListingView(PostSort.OLD, ListingPeriod.WEEK),
    )
    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=[1, 2],
        after=None,
        before="p9",
        sort=PostSort.OLD,
        since=frozen_now - timedelta(days=7),
        ignored_by=None,
    )
    calls.count_new_comments.assert_not_awaited()


async def test_front_page_new_comments(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    posts = [Post(id=3, slug="abc12"), Post(id=5, slug="def34")]
    calls.list_posts.return_value = PostPage(posts, "def34")
    calls.count_new_comments.return_value = {3: 2}

    page = await service.front_page(None, None, PostSort.NEW, ListingPeriod.ALL, VIEWER)

    assert page == PostPage(posts, "def34", {3: 2})
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids={1, 4},
        after=None,
        before=None,
        sort=PostSort.NEW,
        since=None,
        ignored_by=7,
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 5])
    calls.list_subscribed_group_ids.assert_awaited_once_with(session, user_id=7)


async def test_group_page_all_time_no_since(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    await service.group_page(
        "Anime",
        "p2",
        None,
        ListingView(PostSort.ACTIVITY, ListingPeriod.ALL),
        None,
        all_subgroups=False,
    )

    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=[1, 2],
        after="p2",
        before=None,
        sort=PostSort.ACTIVITY,
        since=None,
        ignored_by=None,
    )


async def test_group_page_new_comments(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    posts = [Post(id=3, slug="abc12")]
    calls.list_posts.return_value = PostPage(posts, None)
    calls.count_new_comments.return_value = {3: 4}

    result = await service.group_page(
        "Anime",
        None,
        None,
        ListingView(PostSort.NEW, ListingPeriod.ALL),
        VIEWER,
        all_subgroups=False,
    )

    assert result == GroupListing(
        group,
        PostPage(posts, None, {3: 4}),
        has_subgroups=False,
        view=ListingView(PostSort.NEW, ListingPeriod.ALL),
    )
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=[1, 2],
        after=None,
        before=None,
        sort=PostSort.NEW,
        since=None,
        ignored_by=7,
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3])


async def test_group_page_unknown(service: PostService, calls: Calls) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound):
        await service.group_page(
            "nope",
            None,
            None,
            ListingView(PostSort.NEW, ListingPeriod.ALL),
            None,
            all_subgroups=False,
        )

    calls.list_posts.assert_not_awaited()


async def test_group_page_logged_out(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    calls.group_has_subgroups.return_value = True

    listing = await service.group_page(
        "Anime", None, None, ListingView(PostSort.NEW, ListingPeriod.ALL), None, all_subgroups=False
    )

    assert listing.has_subgroups is False
    calls.group_has_subgroups.assert_not_awaited()
    calls.list_subtree_group_ids.assert_awaited_once_with(session, path="anime", subscribed_by=None)


@pytest.mark.parametrize(("all_subgroups", "subscribed_by"), [(False, 7), (True, None)])
@pytest.mark.parametrize("has_subgroups", [True, False])
async def test_group_page_logged_in_subgroups(
    service: PostService,
    session: MagicMock,
    calls: Calls,
    all_subgroups: bool,
    subscribed_by: int | None,
    has_subgroups: bool,
) -> None:
    calls.group_has_subgroups.return_value = has_subgroups

    listing = await service.group_page(
        "Anime",
        None,
        None,
        ListingView(PostSort.NEW, ListingPeriod.ALL),
        VIEWER,
        all_subgroups=all_subgroups,
    )

    assert listing.has_subgroups is has_subgroups
    calls.group_has_subgroups.assert_awaited_once_with(session, path="anime")
    calls.list_subtree_group_ids.assert_awaited_once_with(
        session, path="anime", subscribed_by=subscribed_by
    )


ACTIVITY_ALL = ListingView()
NEW_WEEK = ListingView(PostSort.NEW, ListingPeriod.WEEK)
COMMENTS_THREE_DAYS = ListingView(PostSort.COMMENTS, ListingPeriod.THREE_DAYS)
OLD_ALL = ListingView(PostSort.OLD, ListingPeriod.ALL)


@pytest.mark.parametrize(
    ("saved", "home", "requested", "used", "default_view"),
    [
        (None, ACTIVITY_ALL, None, ACTIVITY_ALL, ACTIVITY_ALL),
        (None, NEW_WEEK, None, NEW_WEEK, NEW_WEEK),
        (ACTIVITY_ALL, NEW_WEEK, None, ACTIVITY_ALL, ACTIVITY_ALL),
        (COMMENTS_THREE_DAYS, NEW_WEEK, None, COMMENTS_THREE_DAYS, COMMENTS_THREE_DAYS),
        (NEW_WEEK, ACTIVITY_ALL, OLD_ALL, OLD_ALL, NEW_WEEK),
    ],
)
async def test_group_page_default_view(
    service: PostService,
    session: MagicMock,
    calls: Calls,
    frozen_now: datetime,
    saved: ListingView | None,
    home: ListingView,
    requested: ListingView | None,
    used: ListingView,
    default_view: ListingView,
) -> None:
    calls.get_group_listing_default.return_value = saved
    viewer = replace(VIEWER, preferences=Preferences(home_sort=home.sort, home_period=home.period))

    listing = await service.group_page("Anime", None, None, requested, viewer, all_subgroups=False)

    assert listing.view == used
    assert listing.default_view == default_view
    assert listing.has_own_default is (saved is not None)
    calls.get_group_listing_default.assert_awaited_once_with(session, user_id=7, group_id=1)
    window = used.period.window
    assert calls.list_posts.await_args.kwargs["sort"] is used.sort
    assert calls.list_posts.await_args.kwargs["since"] == (window and frozen_now - window)


async def test_group_page_default_view_logged_out(service: PostService, calls: Calls) -> None:
    listing = await service.group_page("Anime", None, None, None, None, all_subgroups=False)

    assert listing.view == ACTIVITY_ALL
    assert listing.default_view == ACTIVITY_ALL
    assert listing.has_own_default is False
    calls.get_group_listing_default.assert_not_awaited()
    assert calls.list_posts.await_args.kwargs["sort"] is PostSort.ACTIVITY
    assert calls.list_posts.await_args.kwargs["since"] is None


CURSOR = TimeCursor(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
PREV = TimeCursor(datetime(2026, 12, 20, 13, 0, tzinfo=UTC))


async def test_user_page_all(service: PostService, session: MagicMock, calls: Calls) -> None:
    items: list[Post | Comment] = [Comment(id=9, slug="c9xxxx"), Post(id=3, slug="abc12")]
    calls.list_user_items.return_value = UserItemPage(items, CURSOR, PREV)
    calls.count_new_comments.return_value = {3: 1}

    assert await service.user_page("myuser", None, CURSOR, None, _holder(Grant.COMMENT_REMOVE)) == (
        USER,
        UserPage(items, CURSOR, {3: 1}, PREV),
    )
    calls.list_user_items.assert_awaited_once_with(
        session,
        user_id=USER.id,
        limit=POSTS_PER_PAGE,
        after=CURSOR,
        before=None,
        include_hidden_posts=False,
        include_hidden_comments=True,
    )
    # new comment counts are for posts only
    calls.count_new_comments.assert_awaited_once_with(session, user_id=9, post_ids=[3])
    calls.list_user_posts.assert_not_awaited()
    calls.list_user_comments.assert_not_awaited()


async def test_user_page_all_post_grant(service: PostService, calls: Calls) -> None:
    await service.user_page("myuser", None, None, None, _holder(Grant.POST_REMOVE))

    assert calls.list_user_items.await_args is not None
    assert calls.list_user_items.await_args.kwargs["include_hidden_posts"] is True
    assert calls.list_user_items.await_args.kwargs["include_hidden_comments"] is False


async def test_user_page_posts(service: PostService, session: MagicMock, calls: Calls) -> None:
    viewer = _holder(user_id=8)
    posts = [Post(id=3, slug="abc12")]
    calls.list_user_posts.return_value = UserPostPage(posts, CURSOR, PREV)
    calls.count_new_comments.return_value = {3: 1}

    assert await service.user_page("myuser", ItemKind.POST, None, PREV, viewer) == (
        USER,
        UserPage([*posts], CURSOR, {3: 1}, PREV),
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=8, post_ids=[3])
    calls.get_user_by_username.assert_awaited_once_with(session, "myuser")
    calls.list_user_posts.assert_awaited_once_with(
        session,
        user_id=USER.id,
        limit=POSTS_PER_PAGE,
        after=None,
        before=PREV,
        include_hidden=False,
    )
    calls.list_user_comments.assert_not_awaited()


async def test_user_page_posts_for_owner(service: PostService, calls: Calls) -> None:
    await service.user_page("myuser", ItemKind.POST, None, None, _holder(user_id=USER.id))

    assert calls.list_user_posts.await_args is not None
    assert calls.list_user_posts.await_args.kwargs["include_hidden"] is True


@pytest.mark.parametrize(
    ("grants", "include_hidden"),
    [
        ((Grant.POST_REMOVE,), True),
        # the other remove grant and the lock grants don't show removed posts
        ((Grant.COMMENT_REMOVE, Grant.POST_LOCK), False),
    ],
)
async def test_user_page_posts_grant(
    service: PostService, calls: Calls, grants: tuple[Grant, ...], include_hidden: bool
) -> None:
    await service.user_page("myuser", ItemKind.POST, None, None, _holder(*grants, user_id=8))

    assert calls.list_user_posts.await_args is not None
    assert calls.list_user_posts.await_args.kwargs["include_hidden"] is include_hidden


async def test_user_page_comments(service: PostService, session: MagicMock, calls: Calls) -> None:
    comments = [Comment(id=5, post_id=3)]
    calls.list_user_comments.return_value = UserCommentPage(comments, CURSOR, PREV)

    assert await service.user_page(
        "myuser", ItemKind.COMMENT, CURSOR, None, _holder(user_id=8)
    ) == (USER, UserPage([*comments], CURSOR, {}, PREV))
    calls.list_user_comments.assert_awaited_once_with(
        session,
        user_id=USER.id,
        limit=POSTS_PER_PAGE,
        after=CURSOR,
        before=None,
        include_hidden=False,
    )
    calls.list_user_posts.assert_not_awaited()
    # new comment counts are shown on post entries only
    calls.count_new_comments.assert_not_awaited()


async def test_user_page_comments_hidden_for_others(service: PostService, calls: Calls) -> None:
    # the post remove grant and the lock grants don't show removed comments
    viewer = _holder(Grant.POST_REMOVE, Grant.COMMENT_LOCK, user_id=8)

    await service.user_page("myuser", ItemKind.COMMENT, None, None, viewer)

    assert calls.list_user_comments.await_args is not None
    assert calls.list_user_comments.await_args.kwargs["include_hidden"] is False


async def test_user_page_comments_author(service: PostService, calls: Calls) -> None:
    await service.user_page("myuser", ItemKind.COMMENT, None, None, _holder(user_id=USER.id))

    assert calls.list_user_comments.await_args is not None
    assert calls.list_user_comments.await_args.kwargs["include_hidden"] is True


async def test_user_page_comments_grant_holder(service: PostService, calls: Calls) -> None:
    await service.user_page("myuser", ItemKind.COMMENT, None, None, _holder(Grant.COMMENT_REMOVE))

    assert calls.list_user_comments.await_args is not None
    assert calls.list_user_comments.await_args.kwargs["include_hidden"] is True


@pytest.mark.parametrize("kind", list(ItemKind))
async def test_user_page_unknown_user(service: PostService, calls: Calls, kind: ItemKind) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.user_page("nobody", kind, None, None, _holder(user_id=8))

    calls.list_user_posts.assert_not_awaited()
    calls.list_user_comments.assert_not_awaited()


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

    assert await service.delete_post(actor=VIEWER, slug="ABC12") is post

    assert post.deleted_at is not None
    assert not post.admin_deleted
    session.commit.assert_awaited_once_with()


async def test_delete_post_locks_row(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = Post(id=3, slug="abc12", user_id=USER.id, group=group)

    await service.delete_post(actor=VIEWER, slug="ABC12")

    # a concurrent report waits for the delete, then sees the post deleted
    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)


async def test_delete_post_closes_reports(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = Post(id=3, slug="abc12", user_id=USER.id, group=group)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(session.commit, "commit")

    await service.delete_post(actor=VIEWER, slug="ABC12")

    assert order.mock_calls == [
        call.close_open_reports(
            session, post_id=3, outcome=ReportOutcome.DELETED, closed_by_id=None, at=post.deleted_at
        ),
        call.commit(),
    ]


async def test_delete_post_leaves_comment_reports(
    service: PostService, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = Post(id=3, slug="abc12", user_id=USER.id, group=group)

    await service.delete_post(actor=VIEWER, slug="ABC12")

    assert calls.close_open_reports.await_args is not None
    assert "comment_id" not in calls.close_open_reports.await_args.kwargs


async def test_delete_post_unknown(service: PostService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await service.delete_post(actor=VIEWER, slug="gone1")

    session.commit.assert_not_awaited()


async def test_delete_post_not_author(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    post = Post(id=3, slug="abc12", user_id=8)
    calls.get_post.return_value = post

    with pytest.raises(NotPostAuthor):
        await service.delete_post(actor=VIEWER, slug="abc12")

    assert post.deleted_at is None
    calls.close_open_reports.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_post_already_deleted_is_noop(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    post = Post(id=3, slug="abc12", user_id=USER.id, deleted_at=DELETED_AT)
    calls.get_post.return_value = post

    assert await service.delete_post(actor=VIEWER, slug="abc12") is post

    assert post.deleted_at == DELETED_AT
    calls.close_open_reports.assert_not_awaited()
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
        excerpt="stored",
        tags=["spoiler"],
        pinned_tags=[],
        barred_tags=[],
        created_at=datetime.now(UTC) - age,
    )


async def _edit_post(
    service: PostService,
    *,
    title: str | None = "Old title",
    text: str = "new words",
    tags: str = "spoiler",
) -> Post:
    return await service.edit_post(actor=VIEWER, slug="ABC12", title=title, text=text, tags=tags)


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
    calls.plain_excerpt.assert_called_once_with("<p>html</p>")
    assert post.excerpt == "excerpt"


async def test_edit_post_banned_allowed(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    calls.get_post.return_value = post

    await service.edit_post(actor=_banned(), slug="ABC12", title=None, text="new", tags="")

    assert post.text == "new"
    session.commit.assert_awaited_once_with()


async def test_edit_post_syncs_mentions_before_commit(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.sync_post_mentions, "sync_post_mentions")
    order.attach_mock(session.commit, "commit")

    await _edit_post(service)

    assert [c[0] for c in order.mock_calls] == ["render_markdown", "sync_post_mentions", "commit"]
    calls.sync_post_mentions.assert_awaited_once_with(session, post=post)
    assert post.text == "new words"


async def test_edit_post_adds_text_syncs(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE, text=None)
    calls.get_post.return_value = post

    await _edit_post(service)

    calls.sync_post_mentions.assert_awaited_once_with(session, post=post)


async def test_edit_post_clear_text_syncs(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, text=" \n")

    calls.sync_post_mentions.assert_awaited_once_with(session, post=post)


async def test_edit_without_text_change_skips_sync(
    service: PostService, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    # tags only
    await _edit_post(service, text="old words", tags="Frieren")
    # nothing changed
    await _edit_post(service, text="old words", tags="Frieren")
    # title only, in the grace period
    post = _own_post(group, age=timedelta(minutes=1))
    calls.get_post.return_value = post
    await _edit_post(service, title="New title", text="old words")

    assert post.title == "New title"
    calls.sync_post_mentions.assert_not_awaited()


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

    # the post log records the tag change
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    assert post.tags == ["frieren"]
    assert post.text_html == "<p>stored</p>"
    assert post.excerpt == "stored"
    calls.render_markdown.assert_not_called()
    calls.plain_excerpt.assert_not_called()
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
    assert post.excerpt is None
    assert post.edited_at is not None
    calls.render_markdown.assert_not_called()
    calls.plain_excerpt.assert_not_called()
    session.commit.assert_awaited_once_with()


async def test_edit_post_noop(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post

    assert (
        await _edit_post(service, title=" Old title", text="old words\r\n", tags="Spoiler") is post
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
        await service.delete_post(actor=VIEWER, slug="ABC12")

    assert caught.value.slug == "ABC12"
    assert post.deleted_at == deleted_at
    session.commit.assert_not_awaited()


DELETED_AT_SOURCE = datetime(2026, 10, 20, tzinfo=UTC)


async def test_record_visit(
    service: PostService, session: MagicMock, calls: Calls, frozen_now: datetime
) -> None:
    previous = datetime(2026, 12, 10, 9, tzinfo=UTC)
    calls.record_post_visit.return_value = previous
    order = MagicMock()
    order.attach_mock(calls.record_post_visit, "record_post_visit")
    order.attach_mock(session.commit, "commit")

    assert await service.record_visit(Post(id=3, slug="abc12"), VIEWER) == previous

    # recorded visit_lookback (default 5 seconds) early
    assert order.mock_calls == [
        call.record_post_visit(session, user_id=7, post_id=3, at=frozen_now - timedelta(seconds=5)),
        call.commit(),
    ]


async def test_previous_visit(service: PostService, session: MagicMock, calls: Calls) -> None:
    previous = datetime(2026, 12, 10, 9, tzinfo=UTC)
    calls.get_previous_post_visit.return_value = previous

    assert await service.previous_visit(Post(id=3, slug="abc12"), VIEWER) == previous

    calls.get_previous_post_visit.assert_awaited_once_with(session, user_id=7, post_id=3)
    session.commit.assert_not_awaited()


async def test_post_source(service: PostService, session: MagicMock, calls: Calls) -> None:
    post = Post(id=3, slug="abc12", title="Title", text="**hi**")
    calls.get_post.return_value = post

    assert await service.post_source("ABC12", None) == (post, "**hi**")
    calls.get_post.assert_awaited_once_with(session, "ABC12")


@pytest.mark.parametrize(
    ("is_admin", "deleted", "title", "text", "visible"),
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
    is_admin: bool,
    deleted: bool,
    title: str | None,
    text: str | None,
    visible: bool,
) -> None:
    calls.get_post.return_value = Post(
        id=3,
        slug="abc12",
        user_id=USER.id,
        title=title,
        text=text,
        deleted_at=DELETED_AT_SOURCE if deleted else None,
    )
    viewer = _holder(user_id=8, is_admin=is_admin)

    if visible:
        assert (await service.post_source("abc12", viewer))[1] == "body"
    else:
        with pytest.raises(PostNotFound) as caught:
            await service.post_source("abc12", viewer)
        assert caught.value.slug == "abc12"


def _removed_post() -> Post:
    return Post(
        id=3,
        slug="abc12",
        user_id=USER.id,
        title="Title",
        text="body",
        removed_at=DELETED_AT_SOURCE,
        removed_by_id=9,
    )


@pytest.mark.parametrize("viewer", [None, _holder(Grant.COMMENT_REMOVE, user_id=8)])
async def test_post_source_removed_hidden(
    service: PostService, calls: Calls, viewer: Viewer | None
) -> None:
    calls.get_post.return_value = _removed_post()

    with pytest.raises(PostNotFound):
        await service.post_source("abc12", viewer)


@pytest.mark.parametrize(
    "viewer", [_holder(user_id=USER.id), _holder(Grant.POST_REMOVE, user_id=8)]
)
async def test_post_source_removed_visible_to_author(
    service: PostService, calls: Calls, viewer: Viewer
) -> None:
    calls.get_post.return_value = _removed_post()

    assert (await service.post_source("abc12", viewer))[1] == "body"


async def test_post_source_unknown(service: PostService, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await service.post_source("gone1", _holder(user_id=8, is_admin=True))


async def test_post_body_stored(service: PostService, session: MagicMock, calls: Calls) -> None:
    post = Post(id=3, slug="abc12", title="Title", text="**hi**", text_html="<p>stored</p>")
    calls.get_post.return_value = post

    assert await service.post_body("ABC12", None) == (post, "<p>stored</p>")
    calls.get_post.assert_awaited_once_with(session, "ABC12")
    calls.render_markdown.assert_not_called()


async def test_post_body_live(service: PostService, session: MagicMock, calls: Calls) -> None:
    post = Post(id=3, slug="abc12", title="Title", text="**hi**")
    calls.get_post.return_value = post

    assert await service.post_body("abc12", None) == (post, "<p>html</p>")
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("**hi**", "post-abc12", {"anime"})


@pytest.mark.parametrize("viewer", [None, _holder(Grant.COMMENT_REMOVE, user_id=8)])
async def test_post_body_removed_hidden(
    service: PostService, calls: Calls, viewer: Viewer | None
) -> None:
    calls.get_post.return_value = _removed_post()

    with pytest.raises(PostNotFound) as caught:
        await service.post_body("abc12", viewer)
    assert caught.value.slug == "abc12"


async def test_post_body_without_text(service: PostService, calls: Calls) -> None:
    calls.get_post.return_value = Post(id=3, slug="abc12", title="Title", text=None)

    with pytest.raises(PostNotFound):
        await service.post_body("abc12", _holder(user_id=8, is_admin=True))


async def test_post_body_unknown(service: PostService, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await service.post_body("gone1", None)


async def test_edit_post_missing_pinned_tag(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.tags = ["x", "spoiler"]
    post.pinned_tags = ["spoiler"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="x")

    assert caught.value.errors == {
        "tags": 'Tag "spoiler" was added by a moderator and can\'t be removed.'
    }
    assert post.tags == ["x", "spoiler"]
    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_edit_post_barred_tag(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.pinned_tags = ["spoiler"]
    post.barred_tags = ["news"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="spoiler\nnews")

    assert caught.value.errors == {
        "tags": 'Tag "news" was removed by a moderator and can\'t be added.'
    }
    session.commit.assert_not_awaited()


async def test_edit_post_pins_apply_in_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    post.pinned_tags = ["spoiler"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="")

    assert set(caught.value.errors) == {"tags"}
    session.commit.assert_not_awaited()


async def test_edit_post_barred_exact_match_only(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    post.barred_tags = ["a.b"]
    calls.get_post.return_value = post

    await _edit_post(service, tags="spoiler\na")

    assert post.tags == ["spoiler", "a"]
    session.commit.assert_awaited_once_with()


async def test_edit_post_invalid_tags_skip_lock_check(
    service: PostService, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.pinned_tags = ["spoiler"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="\n".join(f"tag {n}" for n in range(11)))

    assert "moderator" not in caught.value.errors["tags"]


async def test_edit_post_logs_tag_change_after_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(session.commit, "commit")

    await _edit_post(service, text="old words", tags="spoiler\nfrieren")

    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=USER.id,
            post_id=3,
            details={"old": ["spoiler"], "new": ["spoiler", "frieren"]},
        ),
        call.commit(),
    ]
    # an author's own edit isn't a moderation action
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()


async def test_edit_post_no_log_in_grace(service: PostService, calls: Calls, group: Group) -> None:
    calls.get_post.return_value = _own_post(group, age=IN_GRACE)

    await _edit_post(service, tags="frieren")

    calls.record_post_log_entry.assert_not_awaited()


@pytest.mark.parametrize("tags", ["spoiler", "Spoiler"])
async def test_edit_post_text_only_no_log(
    service: PostService, session: MagicMock, calls: Calls, group: Group, tags: str
) -> None:
    calls.get_post.return_value = _own_post(group, age=AFTER_GRACE)

    await _edit_post(service, tags=tags)

    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_awaited_once_with()


async def test_edit_post_reorder_no_log(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.tags = ["a", "b"]
    calls.get_post.return_value = post

    await _edit_post(service, text="old words", tags="b\na")

    # saved, with no log entry and no version
    assert post.tags == ["b", "a"]
    calls.record_post_log_entry.assert_not_awaited()
    calls.add_post_edit.assert_not_called()
    session.commit.assert_awaited_once_with()


async def _edit_post_tags(service: PostService, tags: str = "spoiler\nfrieren") -> Post:
    return await service.edit_post_tags(actor=VIEWER, slug="ABC12", tags=tags)


async def test_edit_post_tags_in_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    calls.get_post.return_value = post

    assert await _edit_post_tags(service, " Spoiler\n\nFrieren ") is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.tags == ["spoiler", "frieren"]
    assert post.text == "old words"
    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_awaited_once_with()


async def test_edit_post_tags_after_grace(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(session.commit, "commit")

    await _edit_post_tags(service)

    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=USER.id,
            post_id=3,
            details={"old": ["spoiler"], "new": ["spoiler", "frieren"]},
        ),
        call.commit(),
    ]
    # a tag change alone isn't a version and isn't marked edited
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    assert post.text_html == "<p>stored</p>"
    calls.render_markdown.assert_not_called()
    calls.sync_post_mentions.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()


async def test_edit_post_tags_noop(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _own_post(group, age=AFTER_GRACE)

    await _edit_post_tags(service, "Spoiler")

    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_edit_post_tags_missing_pinned_tag(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.tags = ["x", "spoiler"]
    post.pinned_tags = ["spoiler"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post_tags(service, "X")

    assert caught.value.post is post
    assert caught.value.values == {"tags": "x"}
    assert caught.value.errors == {
        "tags": 'Tag "spoiler" was added by a moderator and can\'t be removed.'
    }
    assert post.tags == ["x", "spoiler"]
    session.commit.assert_not_awaited()


async def test_edit_post_tags_barred_tag(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    post.barred_tags = ["news"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post_tags(service, "spoiler\nnews")

    assert caught.value.errors == {
        "tags": 'Tag "news" was removed by a moderator and can\'t be added.'
    }
    session.commit.assert_not_awaited()


async def test_edit_post_tags_invalid(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.pinned_tags = ["spoiler"]
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post_tags(service, "\n".join(f"tag {n}" for n in range(11)))

    # the limit error, not the pinned tag's
    assert set(caught.value.errors) == {"tags"}
    assert "moderator" not in caught.value.errors["tags"]
    session.commit.assert_not_awaited()


async def test_edit_post_tags_not_author(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.user_id = 8
    calls.get_post.return_value = post

    with pytest.raises(NotPostAuthor):
        await _edit_post_tags(service)

    assert post.tags == ["spoiler"]
    session.commit.assert_not_awaited()


async def test_edit_post_tags_deleted(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    post.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    calls.get_post.return_value = post

    with pytest.raises(PostNotFound) as caught:
        await _edit_post_tags(service)

    assert caught.value.slug == "ABC12"
    session.commit.assert_not_awaited()


async def test_edit_post_tags_unknown(service: PostService, session: MagicMock) -> None:
    with pytest.raises(PostNotFound):
        await _edit_post_tags(service)

    session.commit.assert_not_awaited()


GRANT_ORIGIN = Origin("203.0.113.5", "UA")


def _others_post(group: Group, **values: object) -> Post:
    post = _own_post(group, age=timedelta(days=1))
    post.tags = ["news", "x"]
    for name, value in values.items():
        setattr(post, name, value)
    return post


async def _grant_edit(
    service: PostService,
    viewer: Viewer,
    *,
    title: str | None = None,
    tags: str | None = None,
    reason: str = "",
) -> Post:
    return await service.edit_post_by_grant(
        actor=viewer, slug="ABC12", title=title, tags=tags, reason=reason, origin=GRANT_ORIGIN
    )


def _nothing_written(session: MagicMock, calls: Calls) -> None:
    calls.record_post_log_entry.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_edit_by_grant_tags(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post
    holder = _holder(Grant.EDIT_TAGS)
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    assert await _grant_edit(service, holder, tags="x\nSpoiler", reason=" mark it ") is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.tags == ["x", "spoiler"]
    assert post.pinned_tags == ["spoiler"]
    assert post.barred_tags == ["news"]
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=9,
            post_id=3,
            details={"old": ["news", "x"], "new": ["x", "spoiler"]},
        ),
        call.record_mod_action(
            session,
            action=ModAction.POST_TAGS_EDITED,
            actor_id=9,
            post_id=3,
            post_log_entry_id=21,
            reason="mark it",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_TAGS_EDITED,
            origin=GRANT_ORIGIN,
            actor_id=9,
            target_user_id=USER.id,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_edit_by_grant_skips_sync(service: PostService, calls: Calls, group: Group) -> None:
    calls.get_post.return_value = _others_post(group)

    await _grant_edit(service, _holder(Grant.EDIT_TAGS), tags="x\nSpoiler", reason="mark it")

    calls.notify_post.assert_not_awaited()
    calls.sync_post_mentions.assert_not_awaited()


async def test_edit_by_grant_reverses_pin_and_bar(
    service: PostService, calls: Calls, group: Group
) -> None:
    post = _others_post(group, tags=["spoiler", "x"], pinned_tags=["spoiler"], barred_tags=["news"])
    calls.get_post.return_value = post

    await _grant_edit(service, _holder(Grant.EDIT_TAGS), tags="x\nnews")

    assert post.pinned_tags == ["news"]
    assert post.barred_tags == ["spoiler"]


async def test_edit_by_grant_title(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post

    await _grant_edit(service, _holder(Grant.EDIT_TITLE), title=" New title ")

    assert post.title == "New title"
    calls.record_post_log_entry.assert_awaited_once_with(
        session,
        action=PostLogAction.POST_TITLE_EDITED,
        actor_id=9,
        post_id=3,
        details={"old": "Old title", "new": "New title"},
    )
    calls.record_mod_action.assert_awaited_once_with(
        session,
        action=ModAction.POST_TITLE_EDITED,
        actor_id=9,
        post_id=3,
        post_log_entry_id=21,
        reason=None,
    )
    calls.record_audit_event.assert_called_once_with(
        session,
        action=AuditAction.POST_TITLE_EDITED,
        origin=GRANT_ORIGIN,
        actor_id=9,
        target_user_id=USER.id,
        details={"mod_action_id": 31},
    )
    session.commit.assert_awaited_once_with()


async def test_edit_by_grant_both_writes_two_rows_same_reason(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _others_post(group)

    await _grant_edit(service, _holder(Grant.ALL), title="New title", tags="x", reason="cleanup")

    entries = calls.record_post_log_entry.await_args_list
    assert [entry.kwargs["action"] for entry in entries] == [
        PostLogAction.POST_TAGS_EDITED,
        PostLogAction.POST_TITLE_EDITED,
    ]
    actions = calls.record_mod_action.await_args_list
    assert [a.kwargs["post_log_entry_id"] for a in actions] == [21, 22]
    assert [a.kwargs["reason"] for a in actions] == ["cleanup", "cleanup"]
    assert [e.kwargs["details"] for e in calls.record_audit_event.call_args_list] == [
        {"mod_action_id": 31},
        {"mod_action_id": 32},
    ]
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("title", "tags"),
    [
        (None, "News\nx"),
        (None, "x\nnews"),
        ("Old title ", None),
        ("Old title", "news\nx"),
    ],
)
async def test_edit_by_grant_no_change(
    service: PostService,
    session: MagicMock,
    calls: Calls,
    group: Group,
    title: str | None,
    tags: str | None,
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post

    assert await _grant_edit(service, _holder(Grant.ALL), title=title, tags=tags) is post

    assert post.tags == ["news", "x"]
    assert post.pinned_tags == []
    _nothing_written(session, calls)


async def test_edit_by_grant_same_tag_other_spelling(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _others_post(group, tags=["spoilers frieren"])
    calls.get_post.return_value = post

    await _grant_edit(service, _holder(Grant.EDIT_TAGS), tags="Spoilers_Frieren")

    assert post.tags == ["spoilers frieren"]
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("grants", "title", "tags", "own"),
    [
        ((Grant.ALL,), None, None, False),
        ((Grant.EDIT_TAGS,), "New title", None, False),
        ((Grant.EDIT_TITLE,), None, "x", False),
        ((Grant.EDIT_TITLE,), "New title", "x", False),
        ((), "New title", None, False),
        # an author edits their own post through edit_post, grants or not
        ((Grant.ALL,), None, "x", True),
        ((Grant.ALL,), "New title", None, True),
    ],
)
async def test_edit_by_grant_refused(
    service: PostService,
    session: MagicMock,
    calls: Calls,
    group: Group,
    grants: tuple[Grant, ...],
    title: str | None,
    tags: str | None,
    own: bool,
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post

    with pytest.raises(NotAllowed):
        await _grant_edit(
            service, _holder(*grants, user_id=USER.id if own else 9), title=title, tags=tags
        )

    assert (post.title, post.tags) == ("Old title", ["news", "x"])
    _nothing_written(session, calls)


async def test_edit_by_grant_deleted_post(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _others_post(group, deleted_at=DELETED_AT)

    with pytest.raises(PostNotFound) as caught:
        await _grant_edit(service, _holder(Grant.ALL), title="New title")

    assert caught.value.slug == "ABC12"
    _nothing_written(session, calls)


async def test_edit_by_grant_removed_hidden(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _others_post(group, removed_at=DELETED_AT, removed_by_id=5)

    # holds the tags grant but not post.remove, so the removed post is unknown to them
    with pytest.raises(PostNotFound):
        await _grant_edit(service, _holder(Grant.EDIT_TAGS), tags="news")

    _nothing_written(session, calls)


async def test_edit_by_grant_removed_visible(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _others_post(group, removed_at=DELETED_AT, removed_by_id=5)

    await _grant_edit(service, _holder(Grant.EDIT_TAGS, Grant.POST_REMOVE), tags="news\ny")

    session.commit.assert_awaited_once()


async def test_edit_by_grant_unknown_post(
    service: PostService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await _grant_edit(service, _holder(Grant.ALL), title="New title")

    _nothing_written(session, calls)


async def test_edit_by_grant_invalid(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _grant_edit(
            service,
            _holder(Grant.ALL),
            title="  ",
            tags="\n".join(f"Tag {n}" for n in range(11)),
            reason=" " + "r" * 501,
        )

    assert caught.value.post is post
    assert set(caught.value.errors) == {"title", "tags", "reason"}
    assert caught.value.values == {
        "title": "",
        "tags": "\n".join(f"tag {n}" for n in range(11)),
        "reason": "r" * 501,
    }
    assert (post.title, post.tags) == ("Old title", ["news", "x"])
    _nothing_written(session, calls)


async def test_edit_by_grant_invalid_values_hold_only_submitted(
    service: PostService, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _others_post(group)

    with pytest.raises(PostEditInvalid) as caught:
        await _grant_edit(service, _holder(Grant.EDIT_TITLE), title="", reason="why")

    assert caught.value.values == {"title": "", "reason": "why"}
    assert set(caught.value.errors) == {"title"}


async def test_edit_by_grant_admin(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post

    await _grant_edit(service, _holder(is_admin=True), title="New title", tags="x")

    assert (post.title, post.tags) == ("New title", ["x"])
    session.commit.assert_awaited_once_with()


async def test_edit_by_grant_no_post_edit_row(
    service: PostService, calls: Calls, group: Group
) -> None:
    post = _others_post(group)
    calls.get_post.return_value = post

    await _grant_edit(service, _holder(Grant.ALL), title="New title", tags="x")

    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None


def _title_holder() -> Viewer:
    holder = Viewer(
        id=USER.id,
        username="MyUser",
        is_admin=False,
        grants=frozenset({Grant.EDIT_TITLE}),
        ban=None,
    )
    return holder


async def test_edit_post_title_after_grace_with_grant(
    service: PostService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(session.commit, "commit")

    await service.edit_post(
        actor=_title_holder(), slug="ABC12", title="New title", text="old words", tags="spoiler"
    )

    assert post.title == "New title"
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TITLE_EDITED,
            actor_id=USER.id,
            post_id=3,
            details={"old": "Old title", "new": "New title"},
        ),
        call.commit(),
    ]
    # versions hold text and tags only
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()


async def test_edit_post_title_and_tags_after_grace_with_grant(
    service: PostService, calls: Calls, group: Group
) -> None:
    calls.get_post.return_value = _own_post(group, age=AFTER_GRACE)

    await service.edit_post(
        actor=_title_holder(), slug="ABC12", title="New title", text="old words", tags="frieren"
    )

    calls.add_post_edit.assert_not_called()
    assert [entry.kwargs["action"] for entry in calls.record_post_log_entry.await_args_list] == [
        PostLogAction.POST_TAGS_EDITED,
        PostLogAction.POST_TITLE_EDITED,
    ]


async def test_edit_post_title_in_grace_with_grant_no_log(
    service: PostService, calls: Calls, group: Group
) -> None:
    post = _own_post(group, age=IN_GRACE)
    calls.get_post.return_value = post

    await service.edit_post(
        actor=_title_holder(), slug="ABC12", title="New title", text="old words", tags="spoiler"
    )

    assert post.title == "New title"
    calls.record_post_log_entry.assert_not_awaited()
