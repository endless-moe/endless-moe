from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Unpack
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis

from endless_moe.config import Settings
from endless_moe.data.comments import UserCommentPage
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage, UserPostPage
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.user_activity import UserItemPage
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.models import Comment, Group, ModActionEntry, Post, PostLogEntry, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.listing import (
    FilterKind,
    ListingFilter,
    ListingPeriod,
    ListingView,
    PostSort,
)
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.services import posts as post_service_module
from endless_moe.services import tags as tags_module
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
from tests.unit.builders import (
    PostFields,
    make_comment,
    make_listed_tag,
    make_post,
    make_user,
    make_viewer,
)
from tests.unit.mocks import patch_calls

VIEWER = make_viewer(id=7)
BANNED = make_viewer(id=7, banned=True)
TITLE_HOLDER = make_viewer(Grant.EDIT_TITLE, id=7)
TAG_HOLDER = make_viewer(Grant.EDIT_TAGS, id=7)
LIMIT_KEY = rate_limit_key("post", "7")
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
DELETED_AT = datetime(2026, 10, 20, tzinfo=UTC)


@pytest.fixture
def group() -> Group:
    return Group(id=1, path="anime")


@pytest.fixture
def user() -> User:
    """Return MyUser, who is `VIEWER`."""
    return make_user(id=7, username="MyUser")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, group: Group, user: User) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        post_service_module,
        "add_post_edit",
        "get_group",
        "get_group_listing_default",
        "group_has_subgroups",
        "list_groups",
        "listing_ignores_apply",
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
    calls.list_listed_tags = patch_calls(
        monkeypatch, tags_module, "list_listed_tags"
    ).list_listed_tags
    calls.list_listed_tags.return_value = [
        make_listed_tag(path="ama", mod_only=True),
        make_listed_tag(path="humor"),
        make_listed_tag(path="merch"),
        make_listed_tag(path="news"),
        make_listed_tag(path="series", any_subtag=True),
        make_listed_tag(path="video"),
        make_listed_tag(path="writing"),
    ]
    calls.get_group.return_value = group
    calls.get_group_listing_default.return_value = None
    calls.list_groups.return_value = [group]
    calls.list_group_paths.return_value = {"anime"}
    calls.group_has_subgroups.return_value = False
    calls.list_subscribed_group_ids.return_value = {1, 4}
    calls.list_subtree_group_ids.return_value = [1, 2]
    calls.create_post.return_value = make_post(id=3, title="Title")
    calls.get_post.return_value = None
    calls.list_posts.return_value = PostPage([], None)
    calls.listing_ignores_apply.return_value = False
    calls.list_user_posts.return_value = UserPostPage([], None)
    calls.list_user_comments.return_value = UserCommentPage([], None)
    calls.list_user_items.return_value = UserItemPage([], None)
    calls.count_new_comments.return_value = {}
    calls.get_user_by_username.return_value = user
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
def settings() -> Settings:
    return Settings(database_url="", redis_url="")


@pytest.fixture
def service(session: MagicMock, redis: Redis, settings: Settings) -> PostService:
    return PostService(session, redis, settings)


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    clock = create_autospec(datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(post_service_module, "datetime", clock)
    return NOW


async def test_submit_group(
    service: PostService, session: MagicMock, calls: SimpleNamespace, group: Group
) -> None:
    assert await service.submit_group(VIEWER, "Anime") is group
    calls.get_group.assert_awaited_once_with(session, "Anime")


async def test_submit_group_banned(service: PostService, calls: SimpleNamespace) -> None:
    with pytest.raises(Banned):
        await service.submit_group(BANNED, "anime")

    calls.get_group.assert_not_called()


async def test_submit_group_unknown(service: PostService, calls: SimpleNamespace) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound) as raised:
        await service.submit_group(VIEWER, "nope")

    assert raised.value.path == "nope"


async def test_submit_group_restricted(
    service: PostService, calls: SimpleNamespace, group: Group
) -> None:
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


async def test_submit(
    service: PostService, session: MagicMock, calls: SimpleNamespace, group: Group
) -> None:
    calls.create_post.return_value = make_post(id=3, title="Title", text="one\ntwo")

    post = await _submit(
        service,
        title="  Title  ",
        link="example.com/x",
        text="one\r\ntwo\r\n",
        tags="Spoiler\r\nSeries.Frieren",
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
        tags=["spoiler", "series.frieren"],
    )
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("one\ntwo", "post-abc123", {"anime"})
    assert post.text_html == "<p>html</p>"
    calls.plain_excerpt.assert_called_once_with("<p>html</p>")
    assert post.excerpt == "excerpt"


async def test_submit_banned(service: PostService, calls: SimpleNamespace) -> None:
    with pytest.raises(Banned):
        await _submit(service, actor=BANNED)

    calls.attempt_count.assert_not_called()
    calls.create_post.assert_not_called()


@pytest.mark.parametrize(("link", "text", "tags"), [("", "", ""), ("  ", " \r\n ", "\r\n")])
async def test_submit_without_text(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    group: Group,
    link: str,
    text: str,
    tags: str,
) -> None:
    post = await _submit(service, link=link, text=text, tags=tags)

    calls.create_post.assert_awaited_once_with(
        session, group=group, user_id=7, title="Title", link=None, text=None, tags=[]
    )
    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert post.text_html is None
    calls.plain_excerpt.assert_not_called()
    assert post.excerpt is None
    calls.notify_post.assert_not_awaited()


async def test_submit_order(
    service: PostService, session: MagicMock, calls: SimpleNamespace, redis: Redis
) -> None:
    calls.create_post.return_value = make_post(id=3, title="Title", text="x")
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.notify_post, "notify_post")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    post = await _submit(service, text="x")

    assert order.mock_calls == [
        call.render_markdown("x", "post-abc123", {"anime"}),
        call.notify_post(session, post=post),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]


async def test_submit_under_limit_allowed(
    service: PostService, calls: SimpleNamespace, settings: Settings
) -> None:
    calls.attempt_count.return_value = settings.post_user_limit - 1

    await _submit(service)

    calls.create_post.assert_awaited_once()


async def test_submit_at_limit_refused_before_checking(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    settings: Settings,
    redis: Redis,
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
    service: PostService, session: MagicMock, calls: SimpleNamespace, group: Group
) -> None:
    group.restricted = True

    with pytest.raises(PostingRestricted):
        await _submit(service, title="")

    calls.attempt_count.assert_not_called()
    calls.create_post.assert_not_called()
    session.commit.assert_not_awaited()


async def test_submit_restricted_with_grant(
    service: PostService, session: MagicMock, calls: SimpleNamespace, group: Group
) -> None:
    group.restricted = True

    post = await _submit(service, actor=make_viewer(Grant.POST_RESTRICTED, id=9))

    assert post is calls.create_post.return_value
    assert calls.create_post.await_args.kwargs["group"] is group
    session.commit.assert_awaited_once()


async def test_submit_unknown_group(service: PostService, calls: SimpleNamespace) -> None:
    calls.get_group.return_value = None

    with pytest.raises(GroupNotFound):
        await _submit(service, group_path="nope", title="")

    calls.attempt_count.assert_not_called()
    calls.create_post.assert_not_called()


async def test_submit_collects_every_error(
    service: PostService, session: MagicMock, calls: SimpleNamespace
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


async def test_submit_refused_values_normalized(
    service: PostService, calls: SimpleNamespace
) -> None:
    with pytest.raises(SubmissionInvalid) as raised:
        await _submit(
            service,
            title="  bad\x00title  ",
            link=" example.com ",
            text="a\r\nb",
            tags="News\r\nHumor",
        )

    assert raised.value.errors.keys() == {"title"}
    assert raised.value.values == {
        "title": "bad\x00title",
        "link": "https://example.com/",
        "text": "a\nb",
        "tags": "news\nhumor",
    }


async def test_submit_unlisted_tag_with_grant(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    await _submit(service, actor=TAG_HOLDER, tags="News\nFrieren")

    assert calls.create_post.await_args.kwargs["tags"] == ["news", "frieren"]
    session.commit.assert_awaited_once_with()


async def test_submit_unlisted_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(SubmissionInvalid) as raised:
        await _submit(service, title=" ", link="example.com", text="words", tags="News\nFrieren")

    assert raised.value.errors.keys() == {"title", "tags"}
    assert raised.value.errors["tags"] == 'Tag "frieren" isn\'t on the tag list.'
    assert raised.value.values == {
        "title": "",
        "link": "https://example.com/",
        "text": "words",
        "tags": "news\nfrieren",
    }
    calls.list_listed_tags.assert_awaited_once_with(session)
    calls.create_post.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.usefixtures("frozen_now")
@pytest.mark.parametrize(
    ("after", "before", "sort", "period", "since"),
    [
        ("p2", None, PostSort.COMMENTS, ListingPeriod.THREE_DAYS, NOW - timedelta(days=3)),
        (None, "p9", PostSort.NEW, ListingPeriod.ALL, None),
    ],
)
async def test_front_page_logged_out(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    after: str | None,
    before: str | None,
    sort: PostSort,
    period: ListingPeriod,
    since: datetime | None,
) -> None:
    page = await service.front_page(after, before, sort, period, None)

    assert page is calls.list_posts.return_value
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=None,
        after=after,
        before=before,
        sort=sort,
        since=since,
        ignored_by=None,
        listing_ignores_of=None,
        listing_filter=None,
    )
    calls.count_new_comments.assert_not_awaited()
    calls.listing_ignores_apply.assert_not_awaited()
    calls.list_subscribed_group_ids.assert_not_awaited()


@pytest.mark.usefixtures("frozen_now")
@pytest.mark.parametrize(
    ("after", "before", "view", "since"),
    [
        (None, "p9", ListingView(PostSort.OLD, ListingPeriod.WEEK), NOW - timedelta(days=7)),
        ("p2", None, ListingView(PostSort.ACTIVITY, ListingPeriod.ALL), None),
    ],
)
async def test_group_page_logged_out(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    group: Group,
    after: str | None,
    before: str | None,
    view: ListingView,
    since: datetime | None,
) -> None:
    calls.group_has_subgroups.return_value = True

    result = await service.group_page("Anime", after, before, view, None, all_subgroups=False)

    # a logged-out page includes the posts of every subgroup
    assert result == GroupListing(
        group, calls.list_posts.return_value, has_subgroups=False, view=view
    )
    calls.group_has_subgroups.assert_not_awaited()
    calls.get_group.assert_awaited_once_with(session, "Anime")
    calls.list_subtree_group_ids.assert_awaited_once_with(session, path="anime", subscribed_by=None)
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=[1, 2],
        after=after,
        before=before,
        sort=view.sort,
        since=since,
        ignored_by=None,
        listing_ignores_of=None,
        listing_filter=None,
    )
    calls.count_new_comments.assert_not_awaited()
    calls.listing_ignores_apply.assert_not_awaited()


@pytest.mark.parametrize(("unfiltered", "listing_ignores_of"), [(False, 7), (True, None)])
async def test_front_page_logged_in(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    unfiltered: bool,
    listing_ignores_of: int | None,
) -> None:
    posts = [make_post(id=3, slug="abc12"), make_post(id=5, slug="def34")]
    calls.list_posts.return_value = PostPage(posts, "def34")
    calls.count_new_comments.return_value = {3: 2}
    calls.listing_ignores_apply.return_value = True

    page = await service.front_page(
        None, None, PostSort.NEW, ListingPeriod.ALL, VIEWER, unfiltered=unfiltered
    )

    assert page == PostPage(posts, "def34", {3: 2}, ignores_apply=True)
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids={1, 4},
        after=None,
        before=None,
        sort=PostSort.NEW,
        since=None,
        ignored_by=7,
        listing_ignores_of=listing_ignores_of,
        listing_filter=None,
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3, 5])
    calls.listing_ignores_apply.assert_awaited_once_with(session, user_id=7, viewed=None)
    calls.list_subscribed_group_ids.assert_awaited_once_with(session, user_id=7)


@pytest.mark.parametrize(("unfiltered", "listing_ignores_of"), [(False, 7), (True, None)])
async def test_group_page_logged_in(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    group: Group,
    unfiltered: bool,
    listing_ignores_of: int | None,
) -> None:
    posts = [make_post(id=3, slug="abc12")]
    calls.list_posts.return_value = PostPage(posts, None)
    calls.count_new_comments.return_value = {3: 4}
    calls.listing_ignores_apply.return_value = True

    result = await service.group_page(
        "Anime",
        None,
        None,
        ListingView(PostSort.NEW, ListingPeriod.ALL),
        VIEWER,
        all_subgroups=False,
        unfiltered=unfiltered,
    )

    assert result == GroupListing(
        group,
        PostPage(posts, None, {3: 4}, ignores_apply=True),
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
        listing_ignores_of=listing_ignores_of,
        listing_filter=None,
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=7, post_ids=[3])
    calls.listing_ignores_apply.assert_awaited_once_with(session, user_id=7, viewed=None)


@pytest.mark.parametrize(
    ("all_groups", "group_ids", "subscription_reads"), [(False, {1, 4}, 1), (True, None, 0)]
)
async def test_front_page_filter(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    all_groups: bool,
    group_ids: set[int] | None,
    subscription_reads: int,
) -> None:
    listing_filter = ListingFilter(FilterKind.TAG, "ask")

    page = await service.front_page(
        None,
        None,
        PostSort.NEW,
        ListingPeriod.ALL,
        VIEWER,
        listing_filter=listing_filter,
        all_groups=all_groups,
    )

    assert page == calls.list_posts.return_value
    calls.list_posts.assert_awaited_once_with(
        session,
        limit=POSTS_PER_PAGE,
        group_ids=group_ids,
        after=None,
        before=None,
        sort=PostSort.NEW,
        since=None,
        ignored_by=7,
        listing_ignores_of=7,
        listing_filter=listing_filter,
    )
    calls.listing_ignores_apply.assert_awaited_once_with(session, user_id=7, viewed=listing_filter)
    assert calls.list_subscribed_group_ids.await_count == subscription_reads


async def test_group_page_filter(
    service: PostService, session: MagicMock, calls: SimpleNamespace, group: Group
) -> None:
    listing_filter = ListingFilter(FilterKind.DOMAIN, "example.com")
    view = ListingView(PostSort.NEW, ListingPeriod.ALL)

    result = await service.group_page(
        "Anime", None, None, view, VIEWER, all_subgroups=False, listing_filter=listing_filter
    )

    assert result == GroupListing(
        group, calls.list_posts.return_value, has_subgroups=False, view=view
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
        listing_ignores_of=7,
        listing_filter=listing_filter,
    )
    calls.listing_ignores_apply.assert_awaited_once_with(session, user_id=7, viewed=listing_filter)


async def test_group_page_unknown(service: PostService, calls: SimpleNamespace) -> None:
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


@pytest.mark.parametrize(("all_subgroups", "subscribed_by"), [(False, 7), (True, None)])
@pytest.mark.parametrize("has_subgroups", [True, False])
async def test_group_page_logged_in_subgroups(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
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


@pytest.mark.usefixtures("frozen_now")
@pytest.mark.parametrize(
    ("saved", "home", "requested", "used", "default_view", "since"),
    [
        (None, ACTIVITY_ALL, None, ACTIVITY_ALL, ACTIVITY_ALL, None),
        (None, NEW_WEEK, None, NEW_WEEK, NEW_WEEK, NOW - timedelta(days=7)),
        (ACTIVITY_ALL, NEW_WEEK, None, ACTIVITY_ALL, ACTIVITY_ALL, None),
        (
            COMMENTS_THREE_DAYS,
            NEW_WEEK,
            None,
            COMMENTS_THREE_DAYS,
            COMMENTS_THREE_DAYS,
            NOW - timedelta(days=3),
        ),
        (NEW_WEEK, ACTIVITY_ALL, OLD_ALL, OLD_ALL, NEW_WEEK, None),
    ],
)
async def test_group_page_default_view(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    saved: ListingView | None,
    home: ListingView,
    requested: ListingView | None,
    used: ListingView,
    default_view: ListingView,
    since: datetime | None,
) -> None:
    calls.get_group_listing_default.return_value = saved
    viewer = make_viewer(
        id=7, preferences=Preferences(home_sort=home.sort, home_period=home.period)
    )

    listing = await service.group_page("Anime", None, None, requested, viewer, all_subgroups=False)

    assert listing.view == used
    assert listing.default_view == default_view
    assert listing.has_own_default is (saved is not None)
    calls.get_group_listing_default.assert_awaited_once_with(session, user_id=7, group_id=1)
    assert calls.list_posts.await_args.kwargs["sort"] is used.sort
    assert calls.list_posts.await_args.kwargs["since"] == since


async def test_group_page_default_view_logged_out(
    service: PostService, calls: SimpleNamespace
) -> None:
    listing = await service.group_page("Anime", None, None, None, None, all_subgroups=False)

    assert listing.view == ACTIVITY_ALL
    assert listing.default_view == ACTIVITY_ALL
    assert listing.has_own_default is False
    calls.get_group_listing_default.assert_not_awaited()
    assert calls.list_posts.await_args.kwargs["sort"] is PostSort.ACTIVITY
    assert calls.list_posts.await_args.kwargs["since"] is None


CURSOR = TimeCursor(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
PREV = TimeCursor(datetime(2026, 12, 20, 13, 0, tzinfo=UTC))


async def test_user_page_all(
    service: PostService, session: MagicMock, calls: SimpleNamespace, user: User
) -> None:
    items: list[Post | Comment] = [make_comment(id=9, slug="c9xxxx"), make_post(id=3, slug="abc12")]
    calls.list_user_items.return_value = UserItemPage(items, CURSOR, PREV)
    calls.count_new_comments.return_value = {3: 1}

    assert await service.user_page(
        "myuser", None, CURSOR, None, make_viewer(Grant.COMMENT_REMOVE, id=9)
    ) == (
        user,
        UserPage(items, CURSOR, {3: 1}, PREV),
    )
    calls.list_user_items.assert_awaited_once_with(
        session,
        user_id=7,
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


async def test_user_page_all_post_grant(service: PostService, calls: SimpleNamespace) -> None:
    await service.user_page("myuser", None, None, None, make_viewer(Grant.POST_REMOVE, id=9))

    assert calls.list_user_items.await_args.kwargs["include_hidden_posts"] is True
    assert calls.list_user_items.await_args.kwargs["include_hidden_comments"] is False


async def test_user_page_posts(
    service: PostService, session: MagicMock, calls: SimpleNamespace, user: User
) -> None:
    viewer = make_viewer(id=8)
    posts = [make_post(id=3, slug="abc12")]
    calls.list_user_posts.return_value = UserPostPage(posts, CURSOR, PREV)
    calls.count_new_comments.return_value = {3: 1}

    assert await service.user_page("myuser", ItemKind.POST, None, PREV, viewer) == (
        user,
        UserPage([*posts], CURSOR, {3: 1}, PREV),
    )
    calls.count_new_comments.assert_awaited_once_with(session, user_id=8, post_ids=[3])
    calls.get_user_by_username.assert_awaited_once_with(session, "myuser")
    calls.list_user_posts.assert_awaited_once_with(
        session,
        user_id=7,
        limit=POSTS_PER_PAGE,
        after=None,
        before=PREV,
        include_hidden=False,
    )
    calls.list_user_comments.assert_not_awaited()


@pytest.mark.parametrize(
    ("viewer", "include_hidden"),
    [
        (make_viewer(id=7), True),
        (make_viewer(Grant.POST_REMOVE, id=8), True),
        # the other remove grant and the lock grants don't show removed posts
        (make_viewer(Grant.COMMENT_REMOVE, Grant.POST_LOCK, id=8), False),
    ],
    ids=["owner", "remove grant", "other grants"],
)
async def test_user_page_posts_include_hidden(
    service: PostService, calls: SimpleNamespace, viewer: Viewer, include_hidden: bool
) -> None:
    await service.user_page("myuser", ItemKind.POST, None, None, viewer)

    assert calls.list_user_posts.await_args.kwargs["include_hidden"] is include_hidden


async def test_user_page_comments(
    service: PostService, session: MagicMock, calls: SimpleNamespace, user: User
) -> None:
    comments = [make_comment(id=5)]
    calls.list_user_comments.return_value = UserCommentPage(comments, CURSOR, PREV)

    assert await service.user_page("myuser", ItemKind.COMMENT, CURSOR, None, make_viewer(id=8)) == (
        user,
        UserPage([*comments], CURSOR, {}, PREV),
    )
    calls.list_user_comments.assert_awaited_once_with(
        session,
        user_id=7,
        limit=POSTS_PER_PAGE,
        after=CURSOR,
        before=None,
        include_hidden=False,
    )
    calls.list_user_posts.assert_not_awaited()
    # new comment counts are shown on post entries only
    calls.count_new_comments.assert_not_awaited()


@pytest.mark.parametrize(
    ("viewer", "include_hidden"),
    [
        (make_viewer(id=7), True),
        (make_viewer(Grant.COMMENT_REMOVE, id=8), True),
        # the post remove grant and the lock grants don't show removed comments
        (make_viewer(Grant.POST_REMOVE, Grant.COMMENT_LOCK, id=8), False),
    ],
    ids=["owner", "remove grant", "other grants"],
)
async def test_user_page_comments_include_hidden(
    service: PostService, calls: SimpleNamespace, viewer: Viewer, include_hidden: bool
) -> None:
    await service.user_page("myuser", ItemKind.COMMENT, None, None, viewer)

    assert calls.list_user_comments.await_args.kwargs["include_hidden"] is include_hidden


@pytest.mark.parametrize("kind", list(ItemKind))
async def test_user_page_unknown_user(
    service: PostService, calls: SimpleNamespace, kind: ItemKind
) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.user_page("nobody", kind, None, None, make_viewer(id=8))

    calls.list_user_posts.assert_not_awaited()
    calls.list_user_comments.assert_not_awaited()


async def test_post(service: PostService, session: MagicMock, calls: SimpleNamespace) -> None:
    assert await service.post("abc123") is None
    calls.get_post.assert_awaited_once_with(session, "abc123")


async def test_groups(service: PostService, session: MagicMock, calls: SimpleNamespace) -> None:
    assert await service.groups() == calls.list_groups.return_value
    calls.list_groups.assert_awaited_once_with(session)


async def test_delete_post(
    service: PostService, session: MagicMock, calls: SimpleNamespace, user: User
) -> None:
    post = make_post(id=3, slug="abc12", user=user)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(session.commit, "commit")

    assert await service.delete_post(actor=VIEWER, slug="ABC12") is post

    # the lock makes a concurrent report wait and then see the post as deleted
    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.deleted_at is not None
    assert not post.admin_deleted
    # only passes the post's own id because reports on its comments stay open
    assert order.mock_calls == [
        call.close_open_reports(
            session, post_id=3, outcome=ReportOutcome.DELETED, closed_by_id=None, at=post.deleted_at
        ),
        call.commit(),
    ]


async def test_delete_post_unknown(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(PostNotFound):
        await service.delete_post(actor=VIEWER, slug="gone1")

    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("deleted_at", "error", "message"),
    [
        (None, NotPostAuthor, "not the author of post abc12"),
        # `NotPostAuthor` would confirm that it exists
        (DELETED_AT, PostNotFound, "no post ABC12"),
    ],
    ids=["live", "deleted"],
)
async def test_delete_post_not_author(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    deleted_at: datetime | None,
    error: type[Exception],
    message: str,
) -> None:
    post = make_post(id=3, slug="abc12", user=make_user(id=8), deleted_at=deleted_at)
    calls.get_post.return_value = post

    with pytest.raises(error) as caught:
        await service.delete_post(actor=VIEWER, slug="ABC12")

    assert str(caught.value) == message
    assert post.deleted_at == deleted_at
    calls.close_open_reports.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_post_already_deleted_is_noop(
    service: PostService, session: MagicMock, calls: SimpleNamespace, user: User
) -> None:
    post = make_post(id=3, slug="abc12", user=user, deleted_at=DELETED_AT)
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


def _own_post(*, age: timedelta, **values: Unpack[PostFields]) -> Post:
    """Return `VIEWER`'s post, created `age` ago."""
    defaults: PostFields = {
        "id": 3,
        "slug": "abc12",
        "user": make_user(id=7, username="MyUser"),
        "title": "Old title",
        "text": "old words",
        "text_html": "<p>stored</p>",
        "excerpt": "stored",
        "tags": ["spoiler"],
        "pinned_tags": [],
        "barred_tags": [],
        "created_at": datetime.now(UTC) - age,
    }
    return make_post(**(defaults | values))


async def _edit_post(
    service: PostService,
    *,
    actor: Viewer = VIEWER,
    title: str | None = "Old title",
    text: str = "new words",
    tags: str = "spoiler",
) -> Post:
    return await service.edit_post(actor=actor, slug="ABC12", title=title, text=text, tags=tags)


async def _edit_post_tags(
    service: PostService, tags: str = "spoiler\nseries.frieren", *, actor: Viewer = VIEWER
) -> Post:
    return await service.edit_post_tags(actor=actor, slug="ABC12", tags=tags)


async def test_edit_post_text_after_grace(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post
    # the post's text when the version was saved
    saved: list[str | None] = []
    calls.add_post_edit.side_effect = lambda *_, **__: saved.append(post.text)
    order = MagicMock()
    order.attach_mock(calls.add_post_edit, "add_post_edit")
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.sync_post_mentions, "sync_post_mentions")
    order.attach_mock(session.commit, "commit")

    assert await _edit_post(service) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert saved == ["old words"]
    assert post.edited_at is not None
    assert abs(datetime.now(UTC) - post.edited_at) < timedelta(minutes=1)
    assert order.mock_calls == [
        call.add_post_edit(session, post, at=post.edited_at),
        call.render_markdown("new words", "post-abc12", {"anime"}),
        call.sync_post_mentions(session, post=post),
        call.commit(),
    ]
    assert post.text == "new words"
    assert post.text_html == "<p>html</p>"
    calls.plain_excerpt.assert_called_once_with("<p>html</p>")
    assert post.excerpt == "excerpt"


async def test_edit_post_banned_allowed(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=IN_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, actor=BANNED, title=None, text="new", tags="")

    assert post.text == "new"
    session.commit.assert_awaited_once_with()


async def test_edit_post_adds_text_syncs(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE, text=None)
    calls.get_post.return_value = post

    await _edit_post(service)

    calls.sync_post_mentions.assert_awaited_once_with(session, post=post)


async def test_edit_post_text_and_tags_in_grace(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=IN_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, tags="series.frieren")

    calls.add_post_edit.assert_not_called()
    calls.record_post_log_entry.assert_not_awaited()
    assert post.edited_at is None
    assert post.text == "new words"
    assert post.tags == ["series.frieren"]
    session.commit.assert_awaited_once_with()


async def test_edit_post_tags_only_after_grace(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(session.commit, "commit")

    await _edit_post(service, text="old words", tags="spoiler\nseries.Frieren")

    assert post.tags == ["spoiler", "series.frieren"]
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=7,
            post_id=3,
            details={"old": ["spoiler"], "new": ["spoiler", "series.frieren"]},
        ),
        call.commit(),
    ]
    # tag changes go in the post log instead
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    # an author's own edit isn't a moderation action
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    assert post.text_html == "<p>stored</p>"
    assert post.excerpt == "stored"
    calls.render_markdown.assert_not_called()
    calls.plain_excerpt.assert_not_called()
    calls.sync_post_mentions.assert_not_awaited()


@pytest.mark.parametrize("actor", [VIEWER, TITLE_HOLDER], ids=["author", "author with grant"])
async def test_edit_post_title_in_grace(
    service: PostService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    post = _own_post(age=IN_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, actor=actor, title="  New title ", text="old words")

    assert post.title == "New title"
    assert post.url_path == "/~anime/abc12/new_title"
    assert post.edited_at is None
    calls.add_post_edit.assert_not_called()
    calls.record_post_log_entry.assert_not_awaited()
    calls.sync_post_mentions.assert_not_awaited()
    session.commit.assert_awaited_once_with()


async def test_edit_post_title_after_window(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title="New title", text="typed\r\n", tags="series.Frieren")

    assert caught.value.post is post
    assert caught.value.errors == {"title": TITLE_LOCKED}
    assert caught.value.values == {"title": "New title", "text": "typed", "tags": "series.frieren"}
    assert post.title == "Old title"
    calls.add_post_edit.assert_not_called()
    session.commit.assert_not_awaited()


async def test_edit_post_uses_configured_grace(
    session: MagicMock, redis: Redis, calls: SimpleNamespace
) -> None:
    settings = Settings(database_url="", redis_url="", edit_grace_seconds=30)
    calls.get_post.return_value = _own_post(age=IN_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(PostService(session, redis, settings), title="New title")

    assert caught.value.errors == {"title": "Titles can only be changed in the first 30 seconds."}


async def test_edit_post_title_after_window_replaces_blank_error(
    service: PostService, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = _own_post(age=AFTER_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title=" ")

    assert caught.value.errors == {"title": TITLE_LOCKED}


async def test_edit_post_blank_title_in_grace(service: PostService, calls: SimpleNamespace) -> None:
    calls.get_post.return_value = _own_post(age=IN_GRACE)

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, title=" ")

    assert set(caught.value.errors) == {"title"}
    assert caught.value.errors["title"] != TITLE_LOCKED


async def test_edit_post_title_none_keeps_title(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post

    await _edit_post(service, title=None)

    assert post.title == "Old title"
    assert post.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_edit_post_clear_text(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE, link="https://example.com/")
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
    calls.sync_post_mentions.assert_awaited_once_with(session, post=post)
    session.commit.assert_awaited_once_with()


async def test_edit_post_noop(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post

    assert (
        await _edit_post(service, title=" Old title", text="old words\r\n", tags="Spoiler") is post
    )

    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    calls.sync_post_mentions.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_edit_post_invalid_tags(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = _own_post(age=AFTER_GRACE, pinned_tags=["spoiler"])

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="\n".join(f"tag {n}" for n in range(11)))

    # the limit error, not the pinned tag's
    assert set(caught.value.errors) == {"tags"}
    assert "moderator" not in caught.value.errors["tags"]
    session.commit.assert_not_awaited()


async def test_edit_post_keeps_unlisted_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE, tags=["frieren"])
    calls.get_post.return_value = post

    await _edit_post(service, tags="frieren")

    assert post.text == "new words"
    assert post.tags == ["frieren"]
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize("edit", [_edit_post, _edit_post_tags])
async def test_edit_post_any_tag_with_grant(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    edit: Callable[..., Awaitable[Post]],
) -> None:
    post = _own_post(age=IN_GRACE)
    calls.get_post.return_value = post

    # one tag is only for moderators and the other isn't on the list
    await edit(service, actor=TAG_HOLDER, tags="spoiler\nama\nFrieren")

    assert post.tags == ["spoiler", "ama", "frieren"]
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize("edit", [_edit_post, _edit_post_tags])
async def test_edit_post_adds_unlisted_tag(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    edit: Callable[..., Awaitable[Post]],
) -> None:
    post = _own_post(age=IN_GRACE)
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await edit(service, tags="spoiler\nFrieren")

    assert caught.value.errors == {"tags": 'Tag "frieren" isn\'t on the tag list.'}
    assert caught.value.values["tags"] == "spoiler\nfrieren"
    assert post.tags == ["spoiler"]
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("edit", [_edit_post, _edit_post_tags])
async def test_edit_post_unknown(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    edit: Callable[[PostService], Awaitable[Post]],
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await edit(service)

    session.commit.assert_not_awaited()


@pytest.mark.parametrize("edit", [_edit_post, _edit_post_tags])
@pytest.mark.parametrize(
    ("author_id", "deleted_at", "error", "message"),
    [
        (8, None, NotPostAuthor, "not the author of post abc12"),
        (7, DELETED_AT, PostNotFound, "no post ABC12"),
        # `NotPostAuthor` would confirm that it exists
        (8, DELETED_AT, PostNotFound, "no post ABC12"),
    ],
    ids=["not author", "deleted", "deleted not author"],
)
async def test_edit_post_refused(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    edit: Callable[[PostService], Awaitable[Post]],
    author_id: int,
    deleted_at: datetime | None,
    error: type[Exception],
    message: str,
) -> None:
    post = _own_post(age=AFTER_GRACE, user=make_user(id=author_id), deleted_at=deleted_at)
    calls.get_post.return_value = post

    with pytest.raises(error) as caught:
        await edit(service)

    assert str(caught.value) == message
    assert post.text == "old words"
    assert post.tags == ["spoiler"]
    session.commit.assert_not_awaited()


async def test_record_visit(
    service: PostService, session: MagicMock, calls: SimpleNamespace, frozen_now: datetime
) -> None:
    previous = datetime(2026, 12, 10, 9, tzinfo=UTC)
    calls.record_post_visit.return_value = previous
    order = MagicMock()
    order.attach_mock(calls.record_post_visit, "record_post_visit")
    order.attach_mock(session.commit, "commit")

    assert await service.record_visit(make_post(id=3, slug="abc12"), VIEWER) == previous

    # `visit_lookback` is 5 seconds by default
    assert order.mock_calls == [
        call.record_post_visit(session, user_id=7, post_id=3, at=frozen_now - timedelta(seconds=5)),
        call.commit(),
    ]


async def test_previous_visit(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    previous = datetime(2026, 12, 10, 9, tzinfo=UTC)
    calls.get_previous_post_visit.return_value = previous

    assert await service.previous_visit(make_post(id=3, slug="abc12"), VIEWER) == previous

    calls.get_previous_post_visit.assert_awaited_once_with(session, user_id=7, post_id=3)
    session.commit.assert_not_awaited()


async def test_post_source(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, slug="abc12", title="Title", text="**hi**")
    calls.get_post.return_value = post

    assert await service.post_source("ABC12", None) == (post, "**hi**")
    calls.get_post.assert_awaited_once_with(session, "ABC12")


@pytest.mark.parametrize("read", [PostService.post_source, PostService.post_body])
@pytest.mark.parametrize(
    ("viewer", "values"),
    [
        (make_viewer(id=8), {"text": "body", "deleted_at": DELETED_AT}),
        (
            make_viewer(id=8, is_admin=True),
            {"title": None, "text": None, "deleted_at": DELETED_AT},
        ),
        (make_viewer(id=8), {"text": None}),
        (make_viewer(id=8, is_admin=True), {"text": None}),
        (None, {"text": "body", "removed_at": DELETED_AT}),
        (
            make_viewer(Grant.COMMENT_REMOVE, id=8),
            {"text": "body", "removed_at": DELETED_AT},
        ),
    ],
    ids=[
        "deleted",
        "purged, admin",
        "link post",
        "link post, admin",
        "removed, logged out",
        "removed, comment grant",
    ],
)
async def test_post_text_hidden(
    service: PostService,
    calls: SimpleNamespace,
    user: User,
    read: Callable[[PostService, str, Viewer | None], Awaitable[tuple[Post, str]]],
    viewer: Viewer | None,
    values: dict[str, Any],
) -> None:
    calls.get_post.return_value = make_post(id=3, slug="abc12", user=user, **values)

    with pytest.raises(PostNotFound) as caught:
        await read(service, "abc12", viewer)

    assert caught.value.slug == "abc12"


@pytest.mark.parametrize(
    ("viewer", "values"),
    [
        (make_viewer(id=8, is_admin=True), {"deleted_at": DELETED_AT}),
        (make_viewer(id=8, is_admin=True), {}),
        (make_viewer(id=7), {"removed_at": DELETED_AT}),
        (make_viewer(Grant.POST_REMOVE, id=8), {"removed_at": DELETED_AT}),
    ],
    ids=["deleted, admin", "live, admin", "removed, author", "removed, grant"],
)
async def test_post_source_visible(
    service: PostService,
    calls: SimpleNamespace,
    user: User,
    viewer: Viewer,
    values: dict[str, Any],
) -> None:
    calls.get_post.return_value = make_post(id=3, slug="abc12", user=user, text="body", **values)

    assert (await service.post_source("abc12", viewer))[1] == "body"


@pytest.mark.parametrize("read", [PostService.post_source, PostService.post_body])
async def test_post_text_unknown(
    service: PostService,
    calls: SimpleNamespace,
    read: Callable[[PostService, str, Viewer | None], Awaitable[tuple[Post, str]]],
) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await read(service, "gone1", make_viewer(id=8, is_admin=True))


async def test_post_body_stored(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, slug="abc12", title="Title", text="**hi**", text_html="<p>stored</p>")
    calls.get_post.return_value = post

    assert await service.post_body("ABC12", None) == (post, "<p>stored</p>")
    calls.get_post.assert_awaited_once_with(session, "ABC12")
    calls.render_markdown.assert_not_called()


async def test_post_body_live(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, slug="abc12", title="Title", text="**hi**")
    calls.get_post.return_value = post

    assert await service.post_body("abc12", None) == (post, "<p>html</p>")
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("**hi**", "post-abc12", {"anime"})


@pytest.mark.parametrize("age", [IN_GRACE, AFTER_GRACE], ids=["in grace", "after grace"])
async def test_edit_post_missing_pinned_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace, age: timedelta
) -> None:
    post = _own_post(age=age, tags=["news", "spoiler"], pinned_tags=["spoiler"])
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, tags="news")

    assert caught.value.errors == {
        "tags": 'Tag "spoiler" was added by a moderator and can\'t be removed.'
    }
    assert post.tags == ["news", "spoiler"]
    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("actor", [VIEWER, TAG_HOLDER], ids=["author", "author with grant"])
async def test_edit_post_barred_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    post = _own_post(age=AFTER_GRACE, pinned_tags=["spoiler"], barred_tags=["frieren"])
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post(service, actor=actor, tags="spoiler\nfrieren")

    # the tag isn't on the list either, but the moderator's removal is reported first
    assert caught.value.errors == {
        "tags": 'Tag "frieren" was removed by a moderator and can\'t be added.'
    }
    session.commit.assert_not_awaited()


async def test_edit_post_barred_exact_match_only(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=IN_GRACE, barred_tags=["video.amv"])
    calls.get_post.return_value = post

    await _edit_post(service, tags="spoiler\nvideo")

    assert post.tags == ["spoiler", "video"]
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize("tags", ["spoiler", "Spoiler"])
async def test_edit_post_text_only_no_log(
    service: PostService, session: MagicMock, calls: SimpleNamespace, tags: str
) -> None:
    calls.get_post.return_value = _own_post(age=AFTER_GRACE)

    await _edit_post(service, tags=tags)

    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_awaited_once_with()


async def test_edit_post_reorder_no_log(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE, tags=["humor", "writing"])
    calls.get_post.return_value = post

    await _edit_post(service, text="old words", tags="writing\nhumor")

    assert post.tags == ["writing", "humor"]
    calls.record_post_log_entry.assert_not_awaited()
    calls.add_post_edit.assert_not_called()
    session.commit.assert_awaited_once_with()


async def test_edit_post_tags_in_grace(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=IN_GRACE)
    calls.get_post.return_value = post

    assert await _edit_post_tags(service, " Spoiler\n\nSeries . Frieren ") is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.tags == ["spoiler", "series.frieren"]
    assert post.text == "old words"
    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_awaited_once_with()


async def test_edit_post_tags_after_grace(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(session.commit, "commit")

    await _edit_post_tags(service)

    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=7,
            post_id=3,
            details={"old": ["spoiler"], "new": ["spoiler", "series.frieren"]},
        ),
        call.commit(),
    ]
    # a tag change alone doesn't mark the post as edited
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    assert post.text_html == "<p>stored</p>"
    calls.render_markdown.assert_not_called()
    calls.sync_post_mentions.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()


async def test_edit_post_tags_noop(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = _own_post(age=AFTER_GRACE)

    await _edit_post_tags(service, "Spoiler")

    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_edit_post_tags_missing_pinned_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE, tags=["news", "spoiler"], pinned_tags=["spoiler"])
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post_tags(service, "News")

    assert caught.value.post is post
    assert caught.value.values == {"tags": "news"}
    assert caught.value.errors == {
        "tags": 'Tag "spoiler" was added by a moderator and can\'t be removed.'
    }
    assert post.tags == ["news", "spoiler"]
    session.commit.assert_not_awaited()


async def test_edit_post_tags_barred_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=IN_GRACE, barred_tags=["news"])
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post_tags(service, "spoiler\nnews")

    assert caught.value.errors == {
        "tags": 'Tag "news" was removed by a moderator and can\'t be added.'
    }
    session.commit.assert_not_awaited()


async def test_edit_post_tags_invalid(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE, pinned_tags=["spoiler"])
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _edit_post_tags(service, "\n".join(f"tag {n}" for n in range(11)))

    # the limit error, not the pinned tag's
    assert set(caught.value.errors) == {"tags"}
    assert "moderator" not in caught.value.errors["tags"]
    session.commit.assert_not_awaited()


GRANT_ORIGIN = Origin("203.0.113.5", "UA")


def _others_post(**values: Unpack[PostFields]) -> Post:
    """Return MyUser's day-old post, for viewers who didn't write it."""
    defaults: PostFields = {"tags": ["news", "merch"]}
    return _own_post(age=timedelta(days=1), **(defaults | values))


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


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.record_post_log_entry.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_edit_by_grant_tags(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post()
    calls.get_post.return_value = post
    holder = make_viewer(Grant.EDIT_TAGS, id=9)
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    assert await _grant_edit(service, holder, tags="merch\nSpoiler", reason=" mark it ") is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.tags == ["merch", "spoiler"]
    assert post.pinned_tags == ["spoiler"]
    assert post.barred_tags == ["news"]
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=9,
            post_id=3,
            details={"old": ["news", "merch"], "new": ["merch", "spoiler"]},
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
            target_user_id=7,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    calls.notify_post.assert_not_awaited()
    calls.sync_post_mentions.assert_not_awaited()


@pytest.mark.parametrize(
    ("typed", "tags", "pinned", "barred"),
    [
        ("news\nmerch\nama", ["news", "merch", "ama"], ["ama"], []),
        ("news\nFrieren", ["news", "frieren"], ["frieren"], ["merch"]),
    ],
    ids=["mod-only", "unlisted"],
)
async def test_edit_by_grant_any_tag(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    typed: str,
    tags: list[str],
    pinned: list[str],
    barred: list[str],
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    await _grant_edit(service, make_viewer(Grant.EDIT_TAGS, id=9), tags=typed)

    assert (post.tags, post.pinned_tags, post.barred_tags) == (tags, pinned, barred)
    session.commit.assert_awaited_once_with()


async def test_edit_by_grant_reserved_tag(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _grant_edit(service, make_viewer(Grant.EDIT_TAGS, id=9), tags="news\nDomain.x")

    assert caught.value.errors == {"tags": 'Tag "domain.x" isn\'t on the tag list.'}
    assert caught.value.values == {"tags": "news\ndomain.x", "reason": ""}
    assert post.tags == ["news", "merch"]
    _nothing_written(session, calls)


async def test_edit_by_grant_reverses_pin_and_bar(
    service: PostService, calls: SimpleNamespace
) -> None:
    post = _others_post(tags=["spoiler", "merch"], pinned_tags=["spoiler"], barred_tags=["news"])
    calls.get_post.return_value = post

    await _grant_edit(service, make_viewer(Grant.EDIT_TAGS, id=9), tags="merch\nnews")

    assert post.pinned_tags == ["news"]
    assert post.barred_tags == ["spoiler"]


async def test_edit_by_grant_title(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    await _grant_edit(service, make_viewer(Grant.EDIT_TITLE, id=9), title=" New title ")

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
        target_user_id=7,
        details={"mod_action_id": 31},
    )
    session.commit.assert_awaited_once_with()


async def test_edit_by_grant_both_writes_two_rows_same_reason(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    await _grant_edit(
        service, make_viewer(Grant.ALL, id=9), title="New title", tags="merch", reason="cleanup"
    )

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
    calls.add_post_edit.assert_not_called()
    assert post.edited_at is None
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("title", "tags"),
    [
        (None, "News\nmerch"),
        (None, "merch\nnews"),
        ("Old title ", None),
        ("Old title", "news\nmerch"),
    ],
)
async def test_edit_by_grant_no_change(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    title: str | None,
    tags: str | None,
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    assert await _grant_edit(service, make_viewer(Grant.ALL, id=9), title=title, tags=tags) is post

    assert post.tags == ["news", "merch"]
    assert post.pinned_tags == []
    _nothing_written(session, calls)


async def test_edit_by_grant_same_tag_other_spelling(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post(tags=["spoilers frieren"])
    calls.get_post.return_value = post

    await _grant_edit(service, make_viewer(Grant.EDIT_TAGS, id=9), tags="Spoilers_Frieren")

    assert post.tags == ["spoilers frieren"]
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("viewer", "title", "tags"),
    [
        (make_viewer(Grant.ALL, id=9), None, None),
        (make_viewer(Grant.EDIT_TAGS, id=9), "New title", None),
        (make_viewer(Grant.EDIT_TITLE, id=9), None, "x"),
        (make_viewer(Grant.EDIT_TITLE, id=9), "New title", "x"),
        (make_viewer(id=9), "New title", None),
        # an author edits their own post through edit_post, grants or not
        (make_viewer(Grant.ALL, id=7), None, "x"),
        (make_viewer(Grant.ALL, id=7), "New title", None),
    ],
)
async def test_edit_by_grant_refused(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    viewer: Viewer,
    title: str | None,
    tags: str | None,
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    with pytest.raises(NotAllowed):
        await _grant_edit(service, viewer, title=title, tags=tags)

    assert (post.title, post.tags) == ("Old title", ["news", "merch"])
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("viewer", "values"),
    [
        (make_viewer(Grant.ALL, id=9), {"deleted_at": DELETED_AT}),
        # an admin can see the deleted post, but not edit it
        (make_viewer(id=9, is_admin=True), {"deleted_at": DELETED_AT}),
        # holds the tags grant but not post.remove, so the removed post is unknown to them
        (make_viewer(Grant.EDIT_TAGS, id=9), {"removed_at": DELETED_AT, "removed_by_id": 5}),
    ],
    ids=["deleted", "deleted, admin", "removed"],
)
async def test_edit_by_grant_hidden(
    service: PostService,
    session: MagicMock,
    calls: SimpleNamespace,
    viewer: Viewer,
    values: dict[str, Any],
) -> None:
    calls.get_post.return_value = _others_post(**values)

    with pytest.raises(PostNotFound) as caught:
        await _grant_edit(service, viewer, tags="news")

    assert caught.value.slug == "ABC12"
    _nothing_written(session, calls)


async def test_edit_by_grant_removed_visible(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = _others_post(removed_at=DELETED_AT, removed_by_id=5)

    await _grant_edit(
        service, make_viewer(Grant.EDIT_TAGS, Grant.POST_REMOVE, id=9), tags="news\nhumor"
    )

    session.commit.assert_awaited_once()


async def test_edit_by_grant_unknown_post(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(PostNotFound):
        await _grant_edit(service, make_viewer(Grant.ALL, id=9), title="New title")

    _nothing_written(session, calls)


async def test_edit_by_grant_invalid(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    with pytest.raises(PostEditInvalid) as caught:
        await _grant_edit(
            service,
            make_viewer(Grant.ALL, id=9),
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
    assert (post.title, post.tags) == ("Old title", ["news", "merch"])
    _nothing_written(session, calls)


async def test_edit_by_grant_invalid_values_hold_only_submitted(
    service: PostService, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = _others_post()

    with pytest.raises(PostEditInvalid) as caught:
        await _grant_edit(service, make_viewer(Grant.EDIT_TITLE, id=9), title="", reason="why")

    assert caught.value.values == {"title": "", "reason": "why"}
    assert set(caught.value.errors) == {"title"}


async def test_edit_by_grant_admin(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _others_post()
    calls.get_post.return_value = post

    await _grant_edit(service, make_viewer(is_admin=True, id=9), title="New title", tags="merch")

    assert (post.title, post.tags) == ("New title", ["merch"])
    session.commit.assert_awaited_once_with()


async def test_edit_post_title_after_grace_with_grant(
    service: PostService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = _own_post(age=AFTER_GRACE)
    calls.get_post.return_value = post
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(session.commit, "commit")

    await _edit_post(service, actor=TITLE_HOLDER, title="New title", text="old words")

    assert post.title == "New title"
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_TITLE_EDITED,
            actor_id=7,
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
    service: PostService, calls: SimpleNamespace
) -> None:
    calls.get_post.return_value = _own_post(age=AFTER_GRACE)

    await _edit_post(
        service, actor=TITLE_HOLDER, title="New title", text="old words", tags="series.frieren"
    )

    calls.add_post_edit.assert_not_called()
    assert [entry.kwargs["action"] for entry in calls.record_post_log_entry.await_args_list] == [
        PostLogAction.POST_TAGS_EDITED,
        PostLogAction.POST_TITLE_EDITED,
    ]
