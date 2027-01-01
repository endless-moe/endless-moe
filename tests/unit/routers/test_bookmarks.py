import re
from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Comment, Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import (
    BookmarkCommentPage,
    BookmarkItemPage,
    BookmarkPostPage,
    BookmarkState,
)
from endless_moe.services.votes import VoteState
from tests.unit.builders import PostFields, make_comment, make_post, make_user, make_viewer
from tests.unit.routers.pages import comment_vote_form, page_part, post_vote_form

HIDDEN_AT = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CURSOR = TimeCursor.parse("1734567890123456")
PREV = TimeCursor.parse("1734571490123456")

MEMBER = make_viewer()
ADMIN = make_viewer(is_admin=True)


def _page(
    bookmark_service: MagicMock,
    posts: list[Post],
    next_after: TimeCursor | None = None,
    new_comments: dict[int, int] | None = None,
    prev_before: TimeCursor | None = None,
) -> None:
    bookmark_service.posts_page.return_value = BookmarkPostPage(
        posts,
        next_after,
        new_comments or {},
        BookmarkState(post_ids=frozenset(post.id for post in posts)),
        prev_before,
    )


def _comment_page(
    bookmark_service: MagicMock,
    comments: list[Comment],
    next_after: TimeCursor | None = None,
    prev_before: TimeCursor | None = None,
) -> None:
    bookmark_service.comments_page.return_value = BookmarkCommentPage(
        comments,
        next_after,
        BookmarkState(comment_ids=frozenset(c.id for c in comments)),
        prev_before,
    )


def _item_page(
    bookmark_service: MagicMock,
    items: list[Post | Comment],
    next_after: TimeCursor | None = None,
    new_comments: dict[int, int] | None = None,
    prev_before: TimeCursor | None = None,
) -> None:
    bookmark_service.items_page.return_value = BookmarkItemPage(
        items,
        next_after,
        new_comments or {},
        BookmarkState(
            post_ids=frozenset(item.id for item in items if isinstance(item, Post)),
            comment_ids=frozenset(item.id for item in items if isinstance(item, Comment)),
        ),
        prev_before,
    )


@pytest.fixture
def bookmark_service(bookmark_service: MagicMock) -> MagicMock:
    """Return a mock `BookmarkService` with an empty page for each tab."""
    _page(bookmark_service, [])
    _comment_page(bookmark_service, [])
    _item_page(bookmark_service, [])
    return bookmark_service


def _entry(html: str) -> str:
    """Return the first comment entry in `html`."""
    return page_part(html, '<section class="comment-entry">', "</section>")


def test_bookmarks_logged_out(client: TestClient, bookmark_service: MagicMock) -> None:
    response = client.get("/bookmarks")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    bookmark_service.posts_page.assert_not_awaited()
    bookmark_service.items_page.assert_not_awaited()


def test_bookmarks_posts_tab(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    vote_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    post = make_post(
        slug="abc123",
        title="NGNL season 2 announced",
        link="https://example.com/a",
        tags=["news"],
        user=make_user(id=9),
    )
    _page(bookmark_service, [post], new_comments={post.id: 2})
    ignore_service.ignored.return_value = frozenset({post.id})
    vote_service.state.return_value = VoteState(open_post_ids=frozenset({1}))

    response = client.get("/bookmarks?type=post")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/bookmarks">All</a>' in text
    assert '<a href="/bookmarks?type=post" aria-current="page">Posts</a>' in text
    assert '<a href="/bookmarks?type=comment">Comments</a>' in text
    assert '<article id="post-item-abc123" class="post-listing-item">' in text
    assert ">NGNL season 2 announced</a>" in text
    assert '<a href="/~anime">~anime</a>' in text
    assert '<li><a href="/~anime?tag=news">news</a></li>' in text
    assert '(<a href="/~anime?domain=example.com">example.com</a>)' in text
    assert '<span class="post-new-comments">(2 new)</span>' in text
    assert 'action="/~anime/abc123/unbookmark"' in text
    assert 'action="/~anime/abc123/unignore"' in text
    assert '<details class="report-control"' in text
    assert post_vote_form(0, voted=False) in text
    assert 'rel="next"' not in text
    bookmark_service.posts_page.assert_awaited_once_with(logged_in, None, None)
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])
    vote_service.state.assert_awaited_once_with(logged_in, posts=[post])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {9})
    report_service.listing_reports.assert_awaited_once_with(logged_in, [post])
    report_service.form_reasons.assert_awaited_once()


def test_bookmarks_banned_viewer(
    client: TestClient, banned: Viewer, bookmark_service: MagicMock, report_service: MagicMock
) -> None:
    _page(bookmark_service, [make_post(slug="abc123")])

    response = client.get("/bookmarks?type=post")

    assert response.status_code == 200
    assert 'action="/~anime/abc123/unbookmark"' in response.text
    assert "report-control" not in response.text
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    "query",
    [
        "type=junk",
        "type=",
        "type=all",
        "after=bad",
        "after=1734567890123456-abc12",
        "after=",
        "before=bad",
        "before=",
        f"after={CURSOR}&before={CURSOR}",
        f"type=comment&after={CURSOR}&before={CURSOR}",
    ],
)
def test_bookmarks_bad_query(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, query: str
) -> None:
    response = client.get(f"/bookmarks?{query}")

    assert response.status_code == 404
    bookmark_service.posts_page.assert_not_awaited()
    bookmark_service.comments_page.assert_not_awaited()
    bookmark_service.items_page.assert_not_awaited()


@pytest.mark.parametrize(
    ("query", "copy"),
    [
        ("", "No bookmarks"),
        ("?type=post", "No bookmarked posts"),
        ("?type=comment", "No bookmarked comments"),
    ],
)
def test_bookmarks_empty(client: TestClient, logged_in: Viewer, query: str, copy: str) -> None:
    text = client.get(f"/bookmarks{query}").text

    assert f"<p>{copy}</p>" in text
    assert text.count("No bookmark") == 1
    assert "post-listing" not in text


@pytest.mark.parametrize(
    ("fields", "placeholder"),
    [({"removed_at": HIDDEN_AT}, "[removed]"), ({"deleted_at": HIDDEN_AT}, "[deleted]")],
)
def test_bookmarks_hidden_post(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    fields: PostFields,
    placeholder: str,
) -> None:
    values: PostFields = {
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "link": "https://example.com/a",
        "excerpt": "Secret excerpt",
        "tags": ["news"],
        "user": make_user(id=9, username="Poster"),
        **fields,
    }
    _page(bookmark_service, [make_post(**values)])

    text = client.get("/bookmarks?type=post").text

    item = page_part(text, '<article id="post-item-abc123"', "</article>")
    assert f'<a href="/~anime/abc123">{placeholder}</a>' in item
    assert "NGNL" not in item
    assert "Secret excerpt" not in item
    assert "Poster" not in item
    assert "post-tags" not in item
    assert "post-domain" not in item
    assert 'action="/~anime/abc123/unbookmark"' in item
    assert 'class="permalink"' not in item
    assert "report-control" not in item


def test_bookmarks_removed_post_author_sees_it(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    own_post = make_post(
        title="NGNL season 2 announced",
        user=make_user(id=7, username="MyUser"),
        removed_at=HIDDEN_AT,
    )
    _page(bookmark_service, [own_post])

    text = client.get("/bookmarks?type=post").text

    assert ">NGNL season 2 announced</a>" in text
    assert '<span class="removed-label">Removed</span>' in text


@pytest.mark.parametrize(
    ("viewer", "author_id", "label"),
    [
        # only the author and holders of post.remove see that an admin deleted it
        (MEMBER, 9, "Deleted"),
        (MEMBER, 7, "Deleted by an admin"),
        (ADMIN, 9, "Deleted by an admin"),
    ],
    ids=["member", "author", "admin"],
)
def test_bookmarks_admin_deleted_post_label(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    bookmark_service: MagicMock,
    viewer: Viewer,
    author_id: int,
    label: str,
) -> None:
    log_in(viewer)
    post = make_post(user=make_user(id=author_id), deleted_at=HIDDEN_AT, admin_deleted=True)
    _page(bookmark_service, [post])

    text = client.get("/bookmarks?type=post").text

    assert f'<span class="deleted-label">{label}</span>' in text


def test_bookmarks_comments_tab(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    vote_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    comment = make_comment(
        slug="cmt123",
        post=make_post(slug="abc123", title="NGNL season 2 announced"),
        user=make_user(id=9),
        vote_count=3,
    )
    _comment_page(bookmark_service, [comment])
    comment_service.comment_html.return_value = "<p>Great news</p>"
    vote_service.state.return_value = VoteState(
        open_comment_ids=frozenset({5}), comment_ids=frozenset({5})
    )

    response = client.get(f"/bookmarks?type=comment&after={CURSOR}")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/bookmarks?type=comment" aria-current="page">Comments</a>' in text
    entry = _entry(text)
    assert (
        '<p class="comment-entry-on">Comment on '
        '<a href="/~anime/abc123/ngnl_season_2_announced">NGNL season 2 announced</a>'
        ' in <a href="/~anime">~anime</a></p>'
    ) in entry
    assert (
        '<article id="comment-cmt123" class="comment" data-comment-depth="0"'
        ' data-comment-replies="0" data-comment-descendants="0">'
    ) in entry
    assert "<p>Great news</p>" in entry
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert comment_vote_form("Voted (3)", voted=True) in entry
    assert '<details class="report-control"' in entry
    assert "concealed" not in entry
    assert 'rel="next"' not in text
    bookmark_service.comments_page.assert_awaited_once_with(logged_in, CURSOR, None)
    bookmark_service.posts_page.assert_not_awaited()
    comment_service.comment_html.assert_awaited_once_with(comment, logged_in)
    vote_service.state.assert_awaited_once_with(logged_in, comments=[comment])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {9})
    report_service.item_reports.assert_awaited_once_with(logged_in, comment.post, [comment])


@pytest.mark.parametrize(
    ("fields", "placeholder"),
    [({"removed_at": HIDDEN_AT}, "[removed]"), ({"deleted_at": HIDDEN_AT}, "[deleted]")],
)
def test_bookmarks_comment_on_hidden_post(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    fields: PostFields,
    placeholder: str,
) -> None:
    _comment_page(bookmark_service, [make_comment(post=make_post(**fields))])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert f'Comment on {placeholder} in <a href="/~anime">~anime</a>' in entry
    assert "NGNL" not in entry
    # a hidden post doesn't hide the comment
    assert "<p>Great news</p>" in entry


def test_bookmarks_own_comment_on_removed_post(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    post = make_post(tags=["series.frieren"], removed_at=HIDDEN_AT)
    comment = make_comment(slug="cmt123", post=post, user=make_user(id=logged_in.id))
    _comment_page(bookmark_service, [comment])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    text = client.get("/bookmarks?type=comment").text

    assert 'id="edit-tags-cmt123"' in _entry(text)
    # the post's tags are hidden
    assert "data-titles" not in text
    assert "frieren" not in text.replace("<i>spoiler.frieren</i>", "")


def test_bookmarks_hidden_comment(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    comment = make_comment(
        slug="cmt123",
        text="Great news",
        post=make_post(slug="abc123"),
        user=make_user(id=9, username="Commenter"),
        removed_at=HIDDEN_AT,
    )
    _comment_page(bookmark_service, [comment])
    comment_service.comment_html.return_value = None

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert '<div class="comment-text">[removed]</div>' in entry
    assert "Great news" not in entry
    assert "Commenter" not in entry
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert 'class="permalink"' not in entry
    assert "report-control" not in entry
    assert "comment-reply" not in entry


def test_bookmarks_comments_banned_viewer(
    client: TestClient,
    banned: Viewer,
    bookmark_service: MagicMock,
    report_service: MagicMock,
) -> None:
    comment = make_comment(slug="cmt123", post=make_post(slug="abc123"))
    _comment_page(bookmark_service, [comment])

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert "report-control" not in entry
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("post_author_id", "gated"),
    # the post's gate applies unless the viewer wrote the post
    [(9, True), (7, False)],
)
def test_bookmarks_comment_gate(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    post_author_id: int,
    gated: bool,
) -> None:
    post = make_post(tags=["spoiler.frieren"], user=make_user(id=post_author_id))
    _comment_page(bookmark_service, [make_comment(post=post)])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert ('<details class="concealed">' in entry) is gated
    assert "<p>Great news</p>" in entry


def test_bookmarks_comment_gate_hidden_post(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    post = make_post(tags=["spoiler.frieren", "nsfw"], removed_at=HIDDEN_AT)
    _comment_page(bookmark_service, [make_comment(post=post, tags=["spoiler.frieren"])])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    # no sub-tag because the post is removed
    assert '<span class="concealed-label">Spoiler · NSFW</span>' in entry


def test_bookmarks_comment_gate_adds_comment_tags(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    post = make_post(tags=["spoiler.frieren"])
    _comment_page(bookmark_service, [make_comment(post=post, tags=["nsfw"])])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert '<details class="concealed">' in entry
    assert '<span class="concealed-label">Spoiler: frieren · NSFW</span>' in entry


def test_bookmarks_deleted_comment_admin_outline(
    client: TestClient, admin: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    _comment_page(bookmark_service, [make_comment(slug="cmt123", deleted_at=HIDDEN_AT)])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert '<article id="comment-cmt123" class="comment deleted-visible" ' in entry
    assert "<p>Great news</p>" in entry


def test_bookmarks_all_tab(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    ignore_service: MagicMock,
    vote_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    newer = make_post(id=2, slug="new123", user=make_user(id=8, username="Poster"))
    older = make_post(slug="abc123", title="NGNL season 2 announced", user=make_user(id=9))
    comment = make_comment(slug="cmt123", post=older, user=make_user(id=9))
    _item_page(bookmark_service, [newer, comment, older], new_comments={newer.id: 3})
    ignore_service.ignored.return_value = frozenset({older.id})
    comment_service.comment_html.return_value = "<p>Great news</p>"
    vote_service.state.return_value = VoteState(
        open_post_ids=frozenset({1}), open_comment_ids=frozenset({5})
    )

    response = client.get(f"/bookmarks?after={CURSOR}")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/bookmarks" aria-current="page">All</a>' in text
    assert '<a href="/bookmarks?type=post">Posts</a>' in text
    assert '<a href="/bookmarks?type=comment">Comments</a>' in text
    newer_at = text.index('<article id="post-item-new123" class="post-listing-item">')
    comment_at = text.index('<article id="comment-cmt123" class="comment"')
    older_at = text.index('<article id="post-item-abc123" class="post-listing-item">')
    assert newer_at < comment_at < older_at
    assert '<span class="post-new-comments">(3 new)</span>' in text
    assert 'action="/~anime/new123/unbookmark"' in text
    assert 'action="/~anime/new123/ignore"' in text
    assert 'action="/~anime/abc123/unignore"' in text
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in text
    assert (
        '<p class="comment-entry-on">Comment on '
        '<a href="/~anime/abc123/ngnl_season_2_announced">NGNL season 2 announced</a>'
        ' in <a href="/~anime">~anime</a></p>'
    ) in _entry(text)
    assert text.count('<details class="report-control"') == 3
    assert post_vote_form(0, voted=False) in text
    assert comment_vote_form("Vote", voted=False) in text
    assert 'rel="next"' not in text
    bookmark_service.items_page.assert_awaited_once_with(logged_in, CURSOR, None)
    bookmark_service.posts_page.assert_not_awaited()
    bookmark_service.comments_page.assert_not_awaited()
    comment_service.comment_html.assert_awaited_once_with(comment, logged_in)
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {8, 9})
    ignore_service.ignored.assert_awaited_once_with(logged_in, [newer, older])
    vote_service.state.assert_awaited_once_with(logged_in, posts=[newer, older], comments=[comment])
    report_service.listing_reports.assert_awaited_once_with(logged_in, [newer, older])
    report_service.item_reports.assert_awaited_once_with(logged_in, comment.post, [comment])
    report_service.form_reasons.assert_awaited_once()


@pytest.mark.parametrize(
    ("query", "method", "after", "before"),
    [
        (f"before={CURSOR}", "items_page", None, CURSOR),
        (f"type=post&before={CURSOR}", "posts_page", None, CURSOR),
        (f"type=comment&before={CURSOR}", "comments_page", None, CURSOR),
        (f"type=post&after={CURSOR}", "posts_page", CURSOR, None),
    ],
)
def test_bookmarks_cursor(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    query: str,
    method: str,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> None:
    response = client.get(f"/bookmarks?{query}")

    assert response.status_code == 200
    getattr(bookmark_service, method).assert_awaited_once_with(logged_in, after, before)


@pytest.mark.parametrize(
    ("query", "prev", "next", "navs"),
    [
        ("", None, CURSOR, ['<a href="/bookmarks?after=1734567890123456" rel="next">Next</a>']),
        (
            "?type=post",
            None,
            CURSOR,
            ['<a href="/bookmarks?type=post&amp;after=1734567890123456" rel="next">Next</a>'],
        ),
        (
            "?type=comment",
            None,
            CURSOR,
            ['<a href="/bookmarks?type=comment&amp;after=1734567890123456" rel="next">Next</a>'],
        ),
        (
            f"?after={CURSOR}",
            PREV,
            CURSOR,
            [
                '<a href="/bookmarks?before=1734571490123456" rel="prev">Prev</a>'
                '<a href="/bookmarks?after=1734567890123456" rel="next">Next</a>'
            ],
        ),
        (
            f"?type=post&after={CURSOR}",
            PREV,
            CURSOR,
            [
                '<a href="/bookmarks?type=post&amp;before=1734571490123456" rel="prev">Prev</a>'
                '<a href="/bookmarks?type=post&amp;after=1734567890123456" rel="next">Next</a>'
            ],
        ),
        (
            f"?type=comment&after={CURSOR}",
            PREV,
            None,
            ['<a href="/bookmarks?type=comment&amp;before=1734571490123456" rel="prev">Prev</a>'],
        ),
        ("", None, None, []),
    ],
    ids=["all-next", "post-next", "comment-next", "all-both", "post-both", "comment-prev", "none"],
)
def test_bookmarks_pagination(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    query: str,
    prev: TimeCursor | None,
    next: TimeCursor | None,
    navs: list[str],
) -> None:
    # all tabs have the same cursors. `query` picks the tab
    _item_page(bookmark_service, [make_post()], next_after=next, prev_before=prev)
    _page(bookmark_service, [make_post()], next_after=next, prev_before=prev)
    _comment_page(bookmark_service, [make_comment()], next_after=next, prev_before=prev)

    response = client.get(f"/bookmarks{query}")

    assert response.status_code == 200
    assert re.findall(r'<nav class="pagination">(.*?)</nav>', response.text, re.DOTALL) == navs
