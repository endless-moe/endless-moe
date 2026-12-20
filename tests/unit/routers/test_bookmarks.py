from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.bookmarks import BookmarkCursor
from endless_moe.models import Comment, Group, Post, User
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkCommentPage, BookmarkPostPage, BookmarkState

CREATED = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CURSOR = BookmarkCursor.parse("1734567890123456")


def _post(**values: object) -> Post:
    fields: dict[str, object] = {
        "id": 1,
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "user_id": 9,
        "tags": [],
        "comment_count": 0,
        "created_at": CREATED,
        "group": Group(id=1, path="anime"),
        "user": User(id=9, username="Poster"),
    }
    return Post(**(fields | values))


def _page(
    bookmark_service: MagicMock,
    posts: list[Post],
    next_after: BookmarkCursor | None = None,
    new_comments: dict[int, int] | None = None,
) -> None:
    bookmark_service.posts_page.return_value = BookmarkPostPage(
        posts,
        next_after,
        new_comments or {},
        BookmarkState(post_ids=frozenset(post.id for post in posts)),
    )


def test_bookmarks_logged_out(client: TestClient, bookmark_service: MagicMock) -> None:
    response = client.get("/bookmarks")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    bookmark_service.posts_page.assert_not_awaited()


def test_bookmarks_posts_tab(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    post = _post()
    _page(bookmark_service, [post], new_comments={1: 2})

    response = client.get("/bookmarks")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/bookmarks" aria-current="page">Posts</a>' in text
    assert '<a href="/bookmarks?type=comment">Comments</a>' in text
    assert '<article id="post-item-abc123" class="post-listing-item">' in text
    assert ">NGNL season 2 announced</a>" in text
    assert '<a href="/~anime">~anime</a>' in text
    assert '<span class="post-new-comments">(2 new)</span>' in text
    assert 'action="/~anime/abc123/unbookmark"' in text
    assert '<details class="report-control"' in text
    assert 'rel="next"' not in text
    bookmark_service.posts_page.assert_awaited_once_with(logged_in, None)
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {9})
    report_service.listing_reports.assert_awaited_once_with(logged_in, [post])
    report_service.form_reasons.assert_awaited_once()


def test_bookmarks_banned_viewer(
    client: TestClient, banned: Viewer, bookmark_service: MagicMock, report_service: MagicMock
) -> None:
    _page(bookmark_service, [_post()])

    response = client.get("/bookmarks")

    assert response.status_code == 200
    assert 'action="/~anime/abc123/unbookmark"' in response.text
    assert "report-control" not in response.text
    report_service.form_reasons.assert_not_awaited()


def test_bookmarks_type_post(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    _page(bookmark_service, [])

    response = client.get(f"/bookmarks?type=post&after={CURSOR}")

    assert response.status_code == 200
    bookmark_service.posts_page.assert_awaited_once_with(logged_in, CURSOR)


@pytest.mark.parametrize(
    "query", ["type=junk", "type=", "after=bad", "after=1734567890123456-abc12", "after="]
)
def test_bookmarks_bad_query(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, query: str
) -> None:
    response = client.get(f"/bookmarks?{query}")

    assert response.status_code == 404
    bookmark_service.posts_page.assert_not_awaited()


def test_bookmarks_next_link(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    _page(bookmark_service, [_post()], next_after=CURSOR)

    text = client.get("/bookmarks").text

    assert '<a href="/bookmarks?type=post&amp;after=1734567890123456" rel="next">Next</a>' in text


def test_bookmarks_empty(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    _page(bookmark_service, [])

    assert "<p>No bookmarked posts</p>" in client.get("/bookmarks").text


@pytest.mark.parametrize(
    ("values", "placeholder"),
    [({"removed_at": CREATED}, "[removed]"), ({"deleted_at": CREATED}, "[deleted]")],
)
def test_bookmarks_hidden_post(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    values: dict[str, object],
    placeholder: str,
) -> None:
    post = _post(text="Body", excerpt="Secret excerpt", **values)
    _page(bookmark_service, [post])

    text = client.get("/bookmarks").text

    item = text[text.index('<article id="post-item-abc123"') :]
    item = item[: item.index("</article>")]
    assert f'<a href="/~anime/abc123">{placeholder}</a>' in item
    assert "NGNL" not in item
    assert "Secret excerpt" not in item
    assert "Poster" not in item
    assert 'action="/~anime/abc123/unbookmark"' in item
    assert 'class="permalink"' not in item
    assert "report-control" not in item


def test_bookmarks_removed_post_author_sees_it(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    _page(bookmark_service, [_post(user_id=7, removed_at=CREATED)])

    text = client.get("/bookmarks").text

    assert ">NGNL season 2 announced</a>" in text
    assert '<span class="removed-label">Removed</span>' in text


@pytest.mark.parametrize(
    ("viewer", "post_user_id", "label"),
    [
        # named only to the author and holders of post.remove, as on the post page
        (
            Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None),
            9,
            "Deleted",
        ),
        (
            Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None),
            7,
            "Deleted by an admin",
        ),
        (
            Viewer(id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None),
            9,
            "Deleted by an admin",
        ),
    ],
)
def test_bookmarks_admin_deleted_post_label(
    client: TestClient,
    auth: MagicMock,
    bookmark_service: MagicMock,
    viewer: Viewer,
    post_user_id: int,
    label: str,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    _page(bookmark_service, [_post(user_id=post_user_id, deleted_at=CREATED, admin_deleted=True)])

    text = client.get("/bookmarks").text

    assert f'<span class="deleted-label">{label}</span>' in text


def _comment(post: Post | None = None, **values: object) -> Comment:
    fields: dict[str, object] = {
        "id": 12,
        "slug": "cmt123",
        "post_id": 1,
        "user_id": 9,
        "depth": 0,
        "text": "Great news",
        "tags": [],
        "created_at": CREATED,
        "post": post or _post(),
        "user": User(id=9, username="Commenter"),
        "removed_by": None,
    }
    return Comment(**(fields | values))


def _comment_page(
    bookmark_service: MagicMock, comments: list[Comment], next_after: BookmarkCursor | None = None
) -> None:
    bookmark_service.comments_page.return_value = BookmarkCommentPage(
        comments, next_after, BookmarkState(comment_ids=frozenset(c.id for c in comments))
    )


def _entry(text: str) -> str:
    entry = text[text.index('<section class="bookmark-entry">') :]
    return entry[: entry.index("</section>")]


def test_bookmarks_comments_tab(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    comment = _comment()
    _comment_page(bookmark_service, [comment])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    response = client.get(f"/bookmarks?type=comment&after={CURSOR}")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/bookmarks?type=comment" aria-current="page">Comments</a>' in text
    entry = _entry(text)
    assert (
        '<p class="bookmark-comment-on">Comment on '
        '<a href="/~anime/abc123/ngnl_season_2_announced">NGNL season 2 announced</a>'
        ' in <a href="/~anime">~anime</a></p>'
    ) in entry
    assert (
        '<article id="comment-cmt123" class="comment" data-comment-depth="0"'
        ' data-comment-replies="0" data-comment-descendants="0">'
    ) in entry
    assert "<p>Great news</p>" in entry
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert '<details class="report-control"' in entry
    assert "concealed" not in entry
    assert 'rel="next"' not in text
    bookmark_service.comments_page.assert_awaited_once_with(logged_in, CURSOR)
    bookmark_service.posts_page.assert_not_awaited()
    comment_service.comment_html.assert_awaited_once_with(comment, logged_in)
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {9})
    report_service.item_reports.assert_awaited_once_with(logged_in, comment.post, [comment])


@pytest.mark.parametrize(
    ("values", "placeholder"),
    [({"removed_at": CREATED}, "[removed]"), ({"deleted_at": CREATED}, "[deleted]")],
)
def test_bookmarks_comment_on_hidden_post(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    values: dict[str, object],
    placeholder: str,
) -> None:
    _comment_page(bookmark_service, [_comment(_post(**values))])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert f'Comment on {placeholder} in <a href="/~anime">~anime</a>' in entry
    assert "NGNL" not in entry
    # judged apart from its post: the comment is visible
    assert "<p>Great news</p>" in entry


def test_bookmarks_hidden_comment(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    _comment_page(bookmark_service, [_comment(removed_at=CREATED)])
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
    comment_service: MagicMock,
    report_service: MagicMock,
) -> None:
    _comment_page(bookmark_service, [_comment()])

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert "report-control" not in entry
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("post_user_id", "gated"),
    # the post's gate applies unless the viewer wrote the post
    [(9, True), (7, False)],
)
def test_bookmarks_comment_gate(
    client: TestClient,
    logged_in: Viewer,
    bookmark_service: MagicMock,
    comment_service: MagicMock,
    post_user_id: int,
    gated: bool,
) -> None:
    post = _post(tags=["spoiler.frieren"], user_id=post_user_id)
    _comment_page(bookmark_service, [_comment(post)])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert ('<details class="concealed">' in entry) is gated
    assert "<p>Great news</p>" in entry


def test_bookmarks_comment_gate_hidden_post(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    post = _post(tags=["spoiler.frieren", "nsfw"], removed_at=CREATED)
    _comment_page(bookmark_service, [_comment(post, tags=["spoiler.frieren"])])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    # the post page hides a removed post's sub-tags
    assert '<span class="concealed-label">Spoiler · NSFW</span>' in entry


def test_bookmarks_comment_gate_adds_comment_tags(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    post = _post(tags=["spoiler.frieren"])
    _comment_page(bookmark_service, [_comment(post, tags=["nsfw"])])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert '<details class="concealed">' in entry
    assert '<span class="concealed-label">Spoiler: frieren · NSFW</span>' in entry


def test_bookmarks_comments_next_link(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    _comment_page(bookmark_service, [_comment()], next_after=CURSOR)

    text = client.get("/bookmarks?type=comment").text

    assert (
        '<a href="/bookmarks?type=comment&amp;after=1734567890123456" rel="next">Next</a>' in text
    )


def test_bookmarks_comments_empty(
    client: TestClient, logged_in: Viewer, bookmark_service: MagicMock
) -> None:
    _comment_page(bookmark_service, [])

    text = client.get("/bookmarks?type=comment").text

    assert "<p>No bookmarked comments</p>" in text
    assert "No bookmarked posts" not in text


def test_bookmarks_deleted_comment_admin_outline(
    client: TestClient, auth: MagicMock, bookmark_service: MagicMock, comment_service: MagicMock
) -> None:
    admin = Viewer(id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = admin
    _comment_page(bookmark_service, [_comment(deleted_at=CREATED)])
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/bookmarks?type=comment").text)

    assert '<article id="comment-cmt123" class="comment deleted-visible" ' in entry
    assert "<p>Great news</p>" in entry
