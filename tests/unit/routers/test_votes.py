"""The routes in routers/votes.py and the vote controls on posts and comments."""

import re
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import Settings, get_settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.errors import Banned
from endless_moe.lib.cursors import TimeCursor
from endless_moe.main import app
from endless_moe.models import Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.posts import GroupListing
from endless_moe.services.votes import (
    VoteCommentPage,
    VoteItemPage,
    VotePostPage,
    VoteState,
    VotingNotAllowed,
)
from tests.unit.builders import PostFields, make_comment, make_post, make_thread, make_user
from tests.unit.routers.pages import (
    HTMX,
    LISTING_BACK,
    comment_actions,
    comment_vote_form,
    page_part,
    post_article,
    post_vote_form,
    referer,
)

REMOVED_AT = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
OPEN = VoteState(open_post_ids=frozenset({1}))
VOTED = VoteState(open_post_ids=frozenset({1}), post_ids=frozenset({1}))
OPEN_COMMENT = VoteState(open_comment_ids=frozenset({5}))
VOTED_COMMENT = VoteState(open_comment_ids=frozenset({5}), comment_ids=frozenset({5}))
CMT_URL = "/~anime/abc123/comments/cmt123"
CURSOR = TimeCursor.parse("1734567890123456")
PREV = TimeCursor.parse("1734571490123456")

POST_ROUTES = pytest.mark.parametrize(
    ("route", "method"), [("vote", "vote_post"), ("unvote", "unvote_post")]
)
COMMENT_ROUTES = pytest.mark.parametrize(
    ("route", "method"), [("vote", "vote_comment"), ("unvote", "unvote_comment")]
)


@pytest.fixture
def vote_service(vote_service: MagicMock) -> MagicMock:
    """Return a mock `VoteService` with an empty page for each /votes tab."""
    vote_service.items_page.return_value = VoteItemPage([], None, {}, VoteState())
    vote_service.posts_page.return_value = VotePostPage([], None, {}, VoteState())
    vote_service.comments_page.return_value = VoteCommentPage([], None, VoteState())
    return vote_service


# the post routes


@pytest.mark.parametrize(
    ("route", "method", "count", "voted"),
    [("vote", "vote_post", 1, True), ("unvote", "unvote_post", 0, False)],
)
def test_vote_post_htmx(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    route: str,
    method: str,
    count: int,
    voted: bool,
) -> None:
    change = getattr(vote_service, method)
    change.return_value = make_post(slug="abc123", vote_count=count)

    # the group in the URL isn't checked
    response = client.post(f"/~manga/abc123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == post_vote_form(count, voted=voted)
    change.assert_awaited_once_with(logged_in, "abc123")


@POST_ROUTES
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (referer("/~anime?sort=new"), "/~anime?sort=new"),
        ({}, "/~anime/abc123/ngnl_season_2_announced"),
    ],
)
def test_vote_post_no_js(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    route: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    change = getattr(vote_service, method)
    change.return_value = make_post(slug="abc123", title="NGNL season 2 announced")

    response = client.post(f"/~anime/abc123/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location
    change.assert_awaited_once_with(logged_in, "abc123")


@POST_ROUTES
def test_vote_post_logged_out(
    client: TestClient, vote_service: MagicMock, route: str, method: str
) -> None:
    response = client.post(f"/~anime/abc123/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(vote_service, method).assert_not_awaited()


@POST_ROUTES
@pytest.mark.parametrize(
    ("error", "status"), [(PostNotFound("abc123"), 404), (VotingNotAllowed("abc123"), 403)]
)
def test_vote_post_refused(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    route: str,
    method: str,
    error: Exception,
    status: int,
) -> None:
    getattr(vote_service, method).side_effect = error

    assert client.post(f"/~anime/abc123/{route}").status_code == status


@POST_ROUTES
def test_vote_post_banned(
    client: TestClient, banned: Viewer, vote_service: MagicMock, route: str, method: str
) -> None:
    getattr(vote_service, method).side_effect = Banned

    response = client.post(f"/~anime/abc123/{route}")

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


# the comment routes


@pytest.mark.parametrize(
    ("route", "method", "count", "form"),
    [
        ("vote", "vote_comment", 1, comment_vote_form("Voted (1)", voted=True)),
        ("unvote", "unvote_comment", 0, comment_vote_form("Vote", voted=False)),
    ],
)
def test_vote_comment_htmx(
    client: TestClient,
    logged_in: Viewer,
    post_service: MagicMock,
    vote_service: MagicMock,
    post: Post,
    route: str,
    method: str,
    count: int,
    form: str,
) -> None:
    change = getattr(vote_service, method)
    change.return_value = make_comment(vote_count=count)

    # the group in the URL isn't checked
    response = client.post(f"/~manga/abc123/comments/cmt123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == form
    post_service.post.assert_awaited_once_with("abc123")
    change.assert_awaited_once_with(logged_in, post, "cmt123")


@COMMENT_ROUTES
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (referer("/~anime/abc123/ngnl_season_2_announced"), "/~anime/abc123#comment-cmt123"),
        (referer("/notifications?after=abc123"), "/notifications?after=abc123"),
        ({}, "/~anime/abc123/ngnl_season_2_announced#comment-cmt123"),
    ],
)
def test_vote_comment_no_js(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    post: Post,
    route: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    change = getattr(vote_service, method)
    change.return_value = make_comment()

    response = client.post(f"{CMT_URL}/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location
    change.assert_awaited_once_with(logged_in, post, "cmt123")


@COMMENT_ROUTES
def test_vote_comment_logged_out(
    client: TestClient, vote_service: MagicMock, post: Post, route: str, method: str
) -> None:
    response = client.post(f"{CMT_URL}/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(vote_service, method).assert_not_awaited()


@COMMENT_ROUTES
def test_vote_comment_unknown_post(
    client: TestClient,
    logged_in: Viewer,
    post_service: MagicMock,
    vote_service: MagicMock,
    route: str,
    method: str,
) -> None:
    post_service.post.return_value = None

    assert client.post(f"{CMT_URL}/{route}").status_code == 404
    getattr(vote_service, method).assert_not_awaited()


@COMMENT_ROUTES
@pytest.mark.parametrize(
    ("error", "status"), [(CommentNotFound("cmt123"), 404), (VotingNotAllowed("cmt123"), 403)]
)
def test_vote_comment_refused(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    post: Post,
    route: str,
    method: str,
    error: Exception,
    status: int,
) -> None:
    getattr(vote_service, method).side_effect = error

    assert client.post(f"{CMT_URL}/{route}").status_code == status


@COMMENT_ROUTES
def test_vote_comment_banned(
    client: TestClient,
    banned: Viewer,
    vote_service: MagicMock,
    post: Post,
    route: str,
    method: str,
) -> None:
    getattr(vote_service, method).side_effect = Banned

    response = client.post(f"{CMT_URL}/{route}")

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


# the vote box


@pytest.mark.parametrize(
    ("fields", "votes", "expected"),
    [
        ({"vote_count": 0}, OPEN, post_vote_form(0, voted=False)),
        ({"vote_count": 1}, VOTED, post_vote_form(1, voted=True)),
        ({"vote_count": 12}, VoteState(), '<p class="post-vote">12 votes</p>'),
        ({"vote_count": 0}, VoteState(), ""),
        ({"vote_count": 12, "removed_at": REMOVED_AT}, VoteState(), ""),
    ],
    ids=["open", "voted", "count_only", "no_votes", "hidden"],
)
def test_listing_vote_box(
    client: TestClient,
    logged_in: Viewer,
    post_service: MagicMock,
    vote_service: MagicMock,
    fields: PostFields,
    votes: VoteState,
    expected: str,
) -> None:
    post = make_post(**fields)
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )
    vote_service.state.return_value = votes

    text = client.get(LISTING_BACK).text

    # the box is after everything else in the item
    item = page_part(text, '<article id="post-item-abc123"', "</article>")
    assert item.rpartition("</div>")[2].strip() == expected
    assert item.count("post-vote") == expected.count("post-vote")
    vote_service.state.assert_awaited_once_with(logged_in, posts=[post])


def test_post_page_vote_box(
    client: TestClient,
    logged_in: Viewer,
    post_service: MagicMock,
    comment_service: MagicMock,
    vote_service: MagicMock,
) -> None:
    post = make_post(id=1, vote_count=1)
    comment = make_comment(post=post)
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(comment)
    vote_service.state.return_value = VOTED

    article = post_article(client.get(post.url_path).text)

    assert article.rpartition("</div>")[2].strip() == post_vote_form(1, voted=True)
    vote_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[comment])


# the control on comments


@pytest.mark.parametrize(
    ("count", "votes", "expected"),
    [
        (0, OPEN_COMMENT, comment_vote_form("Vote", voted=False)),
        (3, OPEN_COMMENT, comment_vote_form("Vote (3)", voted=False)),
        (3, VOTED_COMMENT, comment_vote_form("Voted (3)", voted=True)),
        (3, VoteState(), '<span class="vote-count">3 votes</span>'),
        (1, VoteState(), '<span class="vote-count">1 vote</span>'),
        (0, VoteState(), ""),
    ],
    ids=["open", "open_with_votes", "voted", "count_only", "one_vote", "no_votes"],
)
def test_comment_vote_control(
    client: TestClient,
    logged_in: Viewer,
    comment_service: MagicMock,
    vote_service: MagicMock,
    post: Post,
    count: int,
    votes: VoteState,
    expected: str,
) -> None:
    comment_service.thread.return_value = make_thread(make_comment(vote_count=count))
    vote_service.state.return_value = votes

    actions = comment_actions(client.get(post.url_path).text, "cmt123")

    # the control is between Link and Bookmark
    between = page_part(actions, ">Link</a>", '<form class="bookmark-control"')
    assert between.removeprefix(">Link</a>").strip() == expected


def test_hidden_comment_vote_control(
    client: TestClient, logged_in: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment = make_comment(vote_count=3, removed_at=REMOVED_AT)
    comment_service.thread.return_value = make_thread(comment, hidden={comment.id})

    article = comment_actions(client.get(post.url_path).text, "cmt123")

    assert "[removed]" in article
    assert "vote" not in article


# the /votes page


def test_votes_logged_out(client: TestClient, vote_service: MagicMock) -> None:
    response = client.get("/votes")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    vote_service.items_page.assert_not_awaited()


@pytest.mark.parametrize(
    "query",
    [
        "type=x",
        "type=",
        "after=bad",
        "before=bad",
        f"after={CURSOR}&before={CURSOR}",
        f"type=comment&after={CURSOR}&before={CURSOR}",
    ],
)
def test_votes_bad_query(
    client: TestClient, logged_in: Viewer, vote_service: MagicMock, query: str
) -> None:
    assert client.get(f"/votes?{query}").status_code == 404

    vote_service.items_page.assert_not_awaited()
    vote_service.posts_page.assert_not_awaited()
    vote_service.comments_page.assert_not_awaited()


@pytest.mark.parametrize(
    ("query", "copy", "days", "period"),
    [
        ("", "No votes", 1, "1 day"),
        ("?type=post", "No votes on posts", 30, "30 days"),
        ("?type=comment", "No votes on comments", 90, "90 days"),
    ],
)
def test_votes_empty(
    client: TestClient, logged_in: Viewer, query: str, copy: str, days: int, period: str
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="", redis_url="", voting_period_seconds=days * 24 * 60 * 60
    )

    text = client.get(f"/votes{query}").text

    assert f"<p>Votes are listed until voting closes, {period} after posting.</p>" in text
    assert f"<p>{copy}</p>" in text
    assert text.count("No votes") == 1
    assert "post-listing" not in text


def test_votes_all_tab(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    ignore_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    newer = make_post(id=2, slug="new123", user=make_user(id=8))
    older = make_post(id=1, slug="abc123", vote_count=2, user=make_user(id=9))
    comment = make_comment(slug="cmt123", post=older, vote_count=3, user=make_user(id=9))
    state = VoteState(
        open_post_ids=frozenset({1, 2}),
        open_comment_ids=frozenset({5}),
        post_ids=frozenset({1, 2}),
        comment_ids=frozenset({5}),
    )
    vote_service.items_page.return_value = VoteItemPage(
        [newer, comment, older], None, {2: 3}, state
    )
    bookmark_service.state.return_value = BookmarkState(
        post_ids=frozenset({2}), comment_ids=frozenset({5})
    )
    ignore_service.ignored.return_value = frozenset({1})
    comment_service.comment_html.return_value = "<p>Great news</p>"

    response = client.get("/votes")

    assert response.status_code == 200
    text = response.text
    assert '<h1 class="heading-main">Votes</h1>' in text
    assert '<a href="/votes" aria-current="page">All</a>' in text
    assert '<a href="/votes?type=post">Posts</a>' in text
    assert '<a href="/votes?type=comment">Comments</a>' in text
    assert "<p>Votes are listed until voting closes, 30 days after posting.</p>" in text
    assert re.findall(r'<article id="([^"]*)"', text) == [
        "post-item-new123",
        "comment-cmt123",
        "post-item-abc123",
    ]
    assert "<p>Great news</p>" in text
    assert '<span class="post-new-comments">(3 new)</span>' in text
    assert 'action="/~anime/new123/unvote"' in text
    assert post_vote_form(2, voted=True) in text
    assert comment_vote_form("Voted (3)", voted=True) in text
    assert 'action="/~anime/new123/unbookmark"' in text
    assert 'action="/~anime/abc123/bookmark"' in text
    assert f'action="{CMT_URL}/unbookmark"' in text
    assert 'action="/~anime/new123/ignore"' in text
    assert 'action="/~anime/abc123/unignore"' in text
    assert text.count('<details class="report-control"') == 3
    vote_service.items_page.assert_awaited_once_with(logged_in, None, None)
    bookmark_service.state.assert_awaited_once_with(
        logged_in, posts=[newer, older], comments=[comment]
    )
    ignore_service.ignored.assert_awaited_once_with(logged_in, [newer, older])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {8, 9})
    report_service.listing_reports.assert_awaited_once_with(logged_in, [newer, older])
    report_service.item_reports.assert_awaited_once_with(logged_in, older, [comment])


def test_votes_posts_tab(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    newer = make_post(id=2, slug="new123", user=make_user(id=8))
    older = make_post(id=1, slug="abc123", vote_count=2, user=make_user(id=9))
    vote_service.posts_page.return_value = VotePostPage([newer, older], None, {2: 3}, VOTED)
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({2}))
    ignore_service.ignored.return_value = frozenset({1})

    response = client.get("/votes?type=post")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/votes">All</a>' in text
    assert '<a href="/votes?type=post" aria-current="page">Posts</a>' in text
    assert "<p>Votes are listed until voting closes, 30 days after posting.</p>" in text
    assert re.findall(r'<article id="([^"]*)"', text) == ["post-item-new123", "post-item-abc123"]
    assert '<span class="post-new-comments">(3 new)</span>' in text
    assert post_vote_form(2, voted=True) in text
    assert 'action="/~anime/new123/unbookmark"' in text
    assert 'action="/~anime/abc123/unignore"' in text
    assert text.count('<details class="report-control"') == 2
    vote_service.posts_page.assert_awaited_once_with(logged_in, None, None)
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[newer, older])
    ignore_service.ignored.assert_awaited_once_with(logged_in, [newer, older])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {8, 9})
    report_service.listing_reports.assert_awaited_once_with(logged_in, [newer, older])


def test_votes_comments_tab(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    newer = make_comment(id=6, slug="cmt456", user=make_user(id=8))
    older = make_comment(id=5, slug="cmt123", vote_count=3, user=make_user(id=9))
    vote_service.comments_page.return_value = VoteCommentPage([newer, older], None, VOTED_COMMENT)
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({5}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    response = client.get("/votes?type=comment")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/votes?type=comment" aria-current="page">Comments</a>' in text
    assert "<p>Votes are listed until voting closes, 30 days after posting.</p>" in text
    assert re.findall(r'<article id="([^"]*)"', text) == ["comment-cmt456", "comment-cmt123"]
    assert text.count('<p class="comment-entry-on">Comment on ') == 2
    assert text.count("<p>Great news</p>") == 2
    assert comment_vote_form("Voted (3)", voted=True) in text
    assert f'action="{CMT_URL}/unbookmark"' in text
    assert text.count('<details class="report-control"') == 2
    vote_service.comments_page.assert_awaited_once_with(logged_in, None, None)
    bookmark_service.state.assert_awaited_once_with(logged_in, comments=[newer, older])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {8, 9})
    assert report_service.item_reports.await_count == 2


def test_votes_banned_viewer(
    client: TestClient, banned: Viewer, vote_service: MagicMock, report_service: MagicMock
) -> None:
    post = make_post(vote_count=12)
    comment = make_comment(post=post, vote_count=3)
    vote_service.items_page.return_value = VoteItemPage([post, comment], None, {}, VoteState())

    response = client.get("/votes")

    assert response.status_code == 200
    assert '<p class="post-vote">12 votes</p>' in response.text
    assert '<span class="vote-count">3 votes</span>' in response.text
    assert "vote-control" not in response.text
    assert "report-control" not in response.text
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("query", "method", "after", "before", "links"),
    [
        (f"after={CURSOR}", "items_page", CURSOR, None, "/votes?"),
        (f"before={CURSOR}", "items_page", None, CURSOR, "/votes?"),
        (f"type=post&after={CURSOR}", "posts_page", CURSOR, None, "/votes?type=post&amp;"),
        (
            f"type=comment&before={CURSOR}",
            "comments_page",
            None,
            CURSOR,
            "/votes?type=comment&amp;",
        ),
    ],
)
def test_votes_pagination(
    client: TestClient,
    logged_in: Viewer,
    vote_service: MagicMock,
    query: str,
    method: str,
    after: TimeCursor | None,
    before: TimeCursor | None,
    links: str,
) -> None:
    # all tabs have the same cursors. `query` picks the tab
    vote_service.items_page.return_value = VoteItemPage([make_post()], CURSOR, {}, OPEN, PREV)
    vote_service.posts_page.return_value = VotePostPage([make_post()], CURSOR, {}, OPEN, PREV)
    vote_service.comments_page.return_value = VoteCommentPage(
        [make_comment()], CURSOR, OPEN_COMMENT, PREV
    )

    response = client.get(f"/votes?{query}")

    assert response.status_code == 200
    assert (
        f'<nav class="pagination"><a href="{links}before=1734571490123456" rel="prev">Prev</a>'
        f'<a href="{links}after=1734567890123456" rel="next">Next</a></nav>'
    ) in response.text
    getattr(vote_service, method).assert_awaited_once_with(logged_in, after, before)
