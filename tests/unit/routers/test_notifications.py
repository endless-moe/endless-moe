from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.notifications import NotificationNotFound
from endless_moe.models import Comment, Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.notifications import NotificationPage, NotificationView
from endless_moe.services.votes import VoteState
from tests.unit.builders import PostFields, make_comment, make_post, make_user, make_viewer
from tests.unit.routers.pages import comment_vote_form, page_part

AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)

MEMBER = make_viewer()
ADMIN = make_viewer(is_admin=True)


def _comment_view(comment: Comment | None = None, **values: object) -> NotificationView:
    """Return a read entry for a reply to the viewer's comment, on a post they can see."""
    comment = comment or make_comment()
    fields: dict[str, object] = {
        "kind": "comment_reply",
        "text": "replied to your comment",
        "created_at": AT,
        "new": False,
        "post": comment.post,
        "post_visible": True,
        "comment": comment,
        "content_html": "<p>Nice reply</p>\n",
        "url": f"{comment.post.url_path}#comment-{comment.slug}",
    }
    return NotificationView(**(fields | values))  # type: ignore[arg-type]


def _post_mention_view(
    post: Post, content_html: str = "<p>Hello MyUser from the post</p>\n"
) -> NotificationView:
    """Return a read entry for a mention of the viewer in `post`."""
    return NotificationView(
        kind="mention",
        text="mentioned you",
        created_at=AT,
        new=False,
        post=post,
        post_visible=True,
        comment=None,
        content_html=content_html,
        url=post.url_path,
    )


def _gate(html: str) -> str:
    """Return the first concealed block in `html`."""
    return page_part(html, '<details class="concealed', "</details>")


def test_notifications_logged_out(client: TestClient, notification_service: MagicMock) -> None:
    response = client.get("/notifications")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    notification_service.page.assert_not_awaited()


def test_notifications_bad_after(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.page.side_effect = NotificationNotFound("nope")

    assert client.get("/notifications?after=nope").status_code == 404
    notification_service.page.assert_awaited_once_with(logged_in, "nope", None)


def test_notifications_empty(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    response = client.get("/notifications")

    assert response.status_code == 200
    text = response.text
    assert ">Notifications</h1>" in text
    assert "Nothing yet." in text
    assert "notification new" not in text
    assert "pagination" not in text
    assert '<a href="/notifications" aria-current="page">Notifications</a></li>' in text
    notification_service.page.assert_awaited_once_with(logged_in, None, None)


def test_notifications_entries_each_wording(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.page.return_value = NotificationPage(
        [_comment_view(kind="comment_reply", text="replied to your comment", new=True)],
        [
            _comment_view(kind="post_reply", text="commented on your post"),
            _comment_view(kind="mention", text="mentioned you"),
        ],
        None,
    )

    text = client.get("/notifications").text

    assert "replied to your comment" in text
    assert "commented on your post" in text
    assert "mentioned you" in text
    assert "Nothing yet." not in text


def test_notifications_new_marker_on_unread_only(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.page.return_value = NotificationPage(
        [_comment_view(new=True)], [_comment_view()], None
    )

    text = client.get("/notifications").text

    assert text.count('<article class="notification new">') == 1
    assert text.count('<article class="notification">') == 1
    assert text.count('<span class="notification-new">New</span>') == 1


def test_notifications_entry(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    comment = make_comment(
        slug="cmt123",
        post=make_post(slug="abc123", title="NGNL season 2 announced"),
        user=make_user(id=8, username="Replier"),
        tags=["spoilers.nge"],
    )
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    text = client.get("/notifications").text

    entry = page_part(text, '<article class="notification', "</article>")
    assert (
        '<a class="notification-post" href="/~anime/abc123/ngnl_season_2_announced">'
        "NGNL season 2 announced</a>"
    ) in entry
    assert '<a class="comment-author" href="/user/Replier">Replier</a>' in entry
    assert "<p>Nice reply</p>" in entry
    assert "<li>spoilers.nge</li>" in entry
    assert (
        '<a class="permalink" href="/~anime/abc123/ngnl_season_2_announced#comment-cmt123">Link</a>'
    ) in entry
    for word in ("Reply", "Report", "Remove", "Edit", "Delete", "Lock"):
        assert word not in entry
    # the bookmark toggle is the only form
    assert entry.count("<form") == 1
    assert '<form class="bookmark-control"' in entry
    assert "official-label" not in text
    assert "official-moderator" not in text
    assert 'rel="prev"' not in text
    assert 'class="pagination"' not in text


@pytest.mark.parametrize(
    ("fields", "title"),
    [
        ({"deleted_at": AT}, "[deleted]"),
        ({"removed_at": AT}, "[removed]"),
        ({"title": None, "deleted_at": AT}, "[deleted]"),
    ],
    ids=["deleted", "removed", "purged"],
)
def test_entry_hidden_post_title(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    fields: PostFields,
    title: str,
) -> None:
    values: PostFields = {"title": "NGNL season 2 announced", **fields}
    view = _comment_view(make_comment(post=make_post(**values)), post_visible=False)
    notification_service.page.return_value = NotificationPage([], [view], None)

    text = client.get("/notifications").text

    assert f'<span class="notification-post">{title}</span>' in text
    assert '<a class="notification-post"' not in text
    assert "NGNL season 2 announced" not in text


def test_notifications_distinguished_comment_label(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    comment = make_comment(distinguished_as="moderator")
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    text = client.get("/notifications").text

    assert '<span class="official-label official-moderator">Moderator</span>' in text
    assert "official official-moderator" in text


def test_notifications_post_mention_shows_post_text(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = make_post(
        slug="abc123",
        title="NGNL season 2 announced",
        user=make_user(id=8, username="Poster"),
    )
    notification_service.page.return_value = NotificationPage([], [_post_mention_view(post)], None)

    text = client.get("/notifications").text

    assert '<a class="post-author" href="/user/Poster">Poster</a>' in text
    assert "<p>Hello MyUser from the post</p>" in text
    assert '<a class="permalink" href="/~anime/abc123/ngnl_season_2_announced">Link</a>' in text


def test_notifications_entry_without_text_has_no_text_block(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    view = _post_mention_view(make_post(), content_html="")
    notification_service.page.return_value = NotificationPage([], [view], None)

    text = client.get("/notifications").text

    assert '<article class="notification">' in text
    assert "notification-text" not in text


@pytest.mark.parametrize(
    ("viewer", "shown"),
    [(MEMBER, "[deleted]"), (ADMIN, "[deleted user]")],
    ids=["member", "admin"],
)
def test_deleted_author(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    notification_service: MagicMock,
    viewer: Viewer,
    shown: str,
) -> None:
    log_in(viewer)
    comment = make_comment(user=make_user(username=None, deleted_at=AT))
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    text = client.get("/notifications").text

    assert f'<span class="comment-author">{shown}</span>' in text
    assert text.count("[deleted") == 1


def test_notifications_next_link(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.page.return_value = NotificationPage([], [_comment_view()], "n0000003")

    text = client.get("/notifications").text

    assert '<nav class="pagination"><a href="?after=n0000003" rel="next">Next</a></nav>' in text


def test_notifications_prev_link(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.page.return_value = NotificationPage(
        [], [_comment_view()], "n0000003", "n0000001"
    )

    text = client.get("/notifications?before=n0000004").text

    assert (
        '<nav class="pagination"><a href="?before=n0000001" rel="prev">Prev</a>'
        '<a href="?after=n0000003" rel="next">Next</a></nav>'
    ) in text
    notification_service.page.assert_awaited_once_with(logged_in, None, "n0000004")


def test_notifications_both_cursors(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    response = client.get("/notifications?after=n0000003&before=n0000001")

    assert response.status_code == 404
    notification_service.page.assert_not_awaited()


def test_notifications_after_passed_to_service(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    client.get("/notifications?after=n0000003")

    notification_service.page.assert_awaited_once_with(logged_in, "n0000003", None)


def test_header_count(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 3

    text = client.get("/notifications").text

    assert (
        '<a href="/notifications" aria-current="page">Notifications</a>'
        ' <span class="unread-count">3</span>'
    ) in text


def test_header_count_excludes_unread_just_shown(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 3
    notification_service.page.return_value = NotificationPage(
        [_comment_view(new=True), _comment_view(new=True)], [], None
    )

    text = client.get("/notifications").text

    assert ' <span class="unread-count">1</span>' in text


def test_header_count_gone_when_all_shown(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 1
    notification_service.page.return_value = NotificationPage([_comment_view(new=True)], [], None)

    assert "unread-count" not in client.get("/notifications").text


def test_notification_post_mention_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = make_post(tags=["spoiler.frieren"])
    notification_service.page.return_value = NotificationPage([], [_post_mention_view(post)], None)

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: frieren</span>' in gate
    assert "<p>Hello MyUser from the post</p>" in gate


def test_notification_comment_on_tagged_post_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    comment = make_comment(post=make_post(tags=["spoiler.frieren"]))
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: frieren</span>' in gate
    assert "<p>Nice reply</p>" in gate


def test_notification_comment_on_hidden_post_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = make_post(tags=["spoiler.frieren"], removed_at=AT)
    view = _comment_view(make_comment(post=post), post_visible=False)
    notification_service.page.return_value = NotificationPage([], [view], None)

    gate = _gate(client.get("/notifications").text)

    # no sub-tag because the post is removed
    assert '<span class="concealed-label">Spoiler</span>' in gate
    assert "<p>Nice reply</p>" in gate


def test_notification_comment_tags_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    comment = make_comment(tags=["nsfw"])
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    text = client.get("/notifications").text
    gate = _gate(text)

    assert '<details class="concealed concealed-nsfw">' in text
    assert '<span class="concealed-label">NSFW</span>' in gate
    assert "<p>Nice reply</p>" in gate
    assert '<li class="tag-nsfw">nsfw</li>' not in gate


def test_notification_shared_tag_label_once(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    comment = make_comment(post=make_post(tags=["spoiler.frieren"]), tags=["spoiler.frieren"])
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: frieren</span>' in gate


def test_notification_post_author_covered_comment_not_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    own_post = make_post(user=make_user(id=7, username="MyUser"), tags=["spoiler.frieren"])
    comment = make_comment(post=own_post, tags=["spoiler.frieren"])
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    assert '<details class="concealed' not in client.get("/notifications").text


def test_notification_post_author_uncovered_comment_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    own_post = make_post(user=make_user(id=7, username="MyUser"), tags=["spoiler.frieren"])
    comment = make_comment(post=own_post, tags=["spoiler.oshi no ko"])
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: oshi no ko</span>' in gate
    assert "<p>Nice reply</p>" in gate


def test_notification_untagged_not_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.page.return_value = NotificationPage(
        [], [_post_mention_view(make_post()), _comment_view()], None
    )

    assert '<details class="concealed' not in client.get("/notifications").text


def test_notification_comment_state(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
    vote_service: MagicMock,
) -> None:
    comment = make_comment(slug="cmt123", post=make_post(slug="abc123"), vote_count=3)
    post = make_post(id=2, slug="def456", vote_count=2)
    notification_service.page.return_value = NotificationPage(
        [_comment_view(comment, new=True)], [_post_mention_view(post)], None
    )
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({comment.id}))
    vote_service.state.return_value = VoteState(
        open_comment_ids=frozenset({5}), comment_ids=frozenset({5})
    )

    text = client.get("/notifications").text

    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in text
    assert 'action="/~anime/def456/bookmark"' in text
    assert comment_vote_form("Voted (3)", voted=True) in text
    # only the comment has a vote control
    assert text.count("vote-") == 1
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[comment])
    vote_service.state.assert_awaited_once_with(logged_in, comments=[comment])


def test_notification_post_mention_bookmarked(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
) -> None:
    post = make_post(slug="abc123")
    notification_service.page.return_value = NotificationPage([], [_post_mention_view(post)], None)
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({post.id}))

    assert 'action="/~anime/abc123/unbookmark"' in client.get("/notifications").text


def test_notification_hidden_comment(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    comment = make_comment(removed_at=AT, vote_count=3)
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)

    text = client.get("/notifications").text

    assert '<article class="notification">' in text
    assert "bookmark-control" not in text
    assert "vote-" not in text


def test_notification_hidden_comment_bookmarked(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
) -> None:
    comment = make_comment(slug="cmt123", post=make_post(slug="abc123"), removed_at=AT)
    notification_service.page.return_value = NotificationPage([], [_comment_view(comment)], None)
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({comment.id}))

    text = client.get("/notifications").text

    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in text
    assert 'action="/~anime/abc123/comments/cmt123/bookmark"' not in text
