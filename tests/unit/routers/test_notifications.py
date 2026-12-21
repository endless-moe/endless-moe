from datetime import UTC, datetime
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from endless_moe.data.notifications import NotificationNotFound
from endless_moe.models import Comment, Group, Post, User
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.notifications import NotificationPage, NotificationView

AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
WORDING = {
    "comment_reply": "replied to your comment",
    "post_reply": "commented on your post",
    "mention": "mentioned you",
}


def _post(**values: object) -> Post:
    fields: dict[str, object] = {
        "id": 1,
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "user_id": 7,
        "text": "Body",
        "tags": [],
        "group": Group(id=1, path="anime"),
        "user": User(id=7, username="MyUser"),
    }
    return Post(**(fields | values))


def _comment_view(
    *, kind: str = "comment_reply", new: bool = False, post: Post | None = None, **values: object
) -> NotificationView:
    post = post or _post()
    comment_fields: dict[str, object] = {
        "id": 3,
        "slug": "cmt123",
        "user_id": 8,
        "user": User(id=8, username="Replier"),
        "text": "Nice",
        "tags": [],
        "post": post,
    }
    comment = Comment(**(comment_fields | {k: v for k, v in values.items() if k != "visible"}))
    return NotificationView(
        kind=kind,
        text=WORDING[kind],
        created_at=AT,
        new=new,
        post=post,
        post_visible=bool(values.get("visible", True)),
        comment=comment,
        content_html="<p>Nice reply</p>\n",
        url=f"{post.url_path}#comment-cmt123",
    )


def _page(
    notification_service: MagicMock,
    *,
    unread: list[NotificationView] | None = None,
    read: list[NotificationView] | None = None,
    next_after: str | None = None,
    prev_before: str | None = None,
) -> None:
    notification_service.page.return_value = NotificationPage(
        unread or [], read or [], next_after, prev_before
    )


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


def test_notifications_passes_viewer_and_no_after(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    response = client.get("/notifications")

    assert response.status_code == 200
    assert ">Notifications</h1>" in response.text
    notification_service.page.assert_awaited_once_with(logged_in, None, None)


def test_notifications_empty(client: TestClient, logged_in: Viewer) -> None:
    response = client.get("/notifications")

    assert "Nothing yet." in response.text
    assert "notification new" not in response.text
    assert "pagination" not in response.text


def test_notifications_entries_each_wording(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(
        notification_service,
        unread=[_comment_view(kind="comment_reply", new=True)],
        read=[_comment_view(kind="post_reply"), _comment_view(kind="mention")],
    )

    text = client.get("/notifications").text

    assert "replied to your comment" in text
    assert "commented on your post" in text
    assert "mentioned you" in text
    assert "Nothing yet." not in text


def test_notifications_new_marker_on_unread_only(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(
        notification_service,
        unread=[_comment_view(new=True)],
        read=[_comment_view()],
    )

    text = client.get("/notifications").text

    assert text.count('<article class="notification new">') == 1
    assert text.count('<article class="notification">') == 1
    assert text.count('<span class="notification-new">New</span>') == 1


def test_notifications_entry_content(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view(tags=["spoilers.nge"])])

    text = client.get("/notifications").text

    assert (
        '<a class="notification-post" href="/~anime/abc123/ngnl_season_2_announced">'
        "NGNL season 2 announced</a>"
    ) in text
    assert '<a class="comment-author" href="/user/Replier">Replier</a>' in text
    assert "<p>Nice reply</p>" in text
    assert "<li>spoilers.nge</li>" in text
    assert (
        '<a class="permalink" href="/~anime/abc123/ngnl_season_2_announced#comment-cmt123">Link</a>'
    ) in text


def test_notifications_no_controls(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view()])

    entry = client.get("/notifications").text.split('<article class="notification', 1)[1]
    entry = entry.split("</article>")[0]

    for word in ("Reply", "Report", "Remove", "Edit", "Delete", "Lock"):
        assert word not in entry
    # the bookmark toggle is the only form
    assert entry.count("<form") == 1
    assert '<form class="bookmark-control"' in entry


def test_entry_hidden_post_title_deleted(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(deleted_at=AT)
    _page(notification_service, read=[_comment_view(post=post, visible=False)])

    text = client.get("/notifications").text

    assert '<span class="notification-post">[deleted]</span>' in text
    assert "NGNL season 2 announced" not in text


def test_entry_hidden_post_title_removed(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(removed_at=AT)
    _page(notification_service, read=[_comment_view(post=post, visible=False)])

    text = client.get("/notifications").text

    assert '<span class="notification-post">[removed]</span>' in text
    assert "NGNL season 2 announced" not in text


def test_entry_hidden_post_title_purged(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(title=None, text=None, deleted_at=AT)
    _page(notification_service, read=[_comment_view(post=post, visible=False)])

    text = client.get("/notifications").text

    assert '<span class="notification-post">[deleted]</span>' in text
    assert '<a class="notification-post"' not in text


def test_notifications_distinguished_comment_label(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view(distinguished_as="moderator")])

    text = client.get("/notifications").text

    assert '<span class="official-label official-moderator">Moderator</span>' in text
    assert "official official-moderator" in text


def test_notifications_undistinguished_comment_no_label(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view()])

    text = client.get("/notifications").text

    assert "official-label" not in text
    assert "official-moderator" not in text


def test_notifications_post_mention_shows_post_text(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(user_id=8, user=User(id=8, username="Poster"))
    view = NotificationView(
        kind="mention",
        text="mentioned you",
        created_at=AT,
        new=False,
        post=post,
        post_visible=True,
        comment=None,
        content_html="<p>Hello MyUser from the post</p>\n",
        url=post.url_path,
    )
    _page(notification_service, read=[view])

    text = client.get("/notifications").text

    assert '<a class="post-author" href="/user/Poster">Poster</a>' in text
    assert "<p>Hello MyUser from the post</p>" in text
    assert '<a class="permalink" href="/~anime/abc123/ngnl_season_2_announced">Link</a>' in text


def test_notifications_entry_without_text_has_no_text_block(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post()
    view = NotificationView(
        kind="mention",
        text="mentioned you",
        created_at=AT,
        new=False,
        post=post,
        post_visible=True,
        comment=None,
        content_html="",
        url=post.url_path,
    )
    _page(notification_service, read=[view])

    assert "notification-text" not in client.get("/notifications").text


def test_deleted_author_reads_deleted(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    gone = User(id=8, username=None, deleted_at=AT)
    _page(notification_service, read=[_comment_view(user=gone)])

    text = client.get("/notifications").text

    assert '<span class="comment-author">[deleted]</span>' in text
    assert "[deleted user]" not in text


def test_deleted_author_admin_reads_deleted_user(
    client: TestClient, auth: MagicMock, notification_service: MagicMock
) -> None:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = admin
    gone = User(id=8, username=None, deleted_at=AT)
    _page(notification_service, read=[_comment_view(user=gone)])

    text = client.get("/notifications").text

    assert '<span class="comment-author">[deleted user]</span>' in text


def test_notifications_next_link(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view()], next_after="n0000003")

    text = client.get("/notifications").text

    assert '<nav class="pagination"><a href="?after=n0000003" rel="next">Next</a></nav>' in text


def test_notifications_prev_link(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(
        notification_service,
        read=[_comment_view()],
        next_after="n0000003",
        prev_before="n0000001",
    )

    text = client.get("/notifications?before=n0000004").text

    assert (
        '<nav class="pagination"><a href="?before=n0000001" rel="prev">Prev</a>'
        '<a href="?after=n0000003" rel="next">Next</a></nav>'
    ) in text
    notification_service.page.assert_awaited_once_with(logged_in, None, "n0000004")


def test_notifications_first_page_has_no_prev(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view()])

    text = client.get("/notifications").text

    assert 'rel="prev"' not in text
    assert 'class="pagination"' not in text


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


def test_header_link_without_count(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/notifications").text

    assert '<a class="logged-in-user-notifications" href="/notifications">Notifications</a>' in text
    assert (
        '<a class="logged-in-user-notifications" href="/notifications">Notifications</a> <span'
        not in text
    )


def test_header_count(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 3

    text = client.get("/notifications").text

    assert (
        '<a class="logged-in-user-notifications" href="/notifications">Notifications</a>'
        ' <span class="unread-count">3</span>'
    ) in text


def test_header_count_excludes_unread_just_shown(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 3
    _page(notification_service, unread=[_comment_view(new=True), _comment_view(new=True)])

    text = client.get("/notifications").text

    assert ' <span class="unread-count">1</span>' in text


def test_header_count_gone_when_all_shown(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 1
    _page(notification_service, unread=[_comment_view(new=True)])

    assert "unread-count" not in client.get("/notifications").text


def _post_mention_view(post: Post) -> NotificationView:
    return NotificationView(
        kind="mention",
        text="mentioned you",
        created_at=AT,
        new=False,
        post=post,
        post_visible=True,
        comment=None,
        content_html="<p>Hello MyUser from the post</p>\n",
        url=post.url_path,
    )


def _gate(text: str) -> str:
    return text.split('<details class="concealed', 1)[1].split("</details>", 1)[0]


def test_notification_post_mention_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(user_id=8, user=User(id=8, username="Poster"), tags=["spoiler.frieren"])
    _page(notification_service, read=[_post_mention_view(post)])

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: frieren</span>' in gate
    assert "<p>Hello MyUser from the post</p>" in gate


def test_notification_comment_on_tagged_post_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(user_id=9, user=User(id=9, username="Poster"), tags=["spoiler.frieren"])
    _page(notification_service, read=[_comment_view(post=post)])

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: frieren</span>' in gate
    assert "<p>Nice reply</p>" in gate


def test_notification_comment_on_hidden_post_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(
        user_id=9, user=User(id=9, username="Poster"), tags=["spoiler.frieren"], removed_at=AT
    )
    _page(notification_service, read=[_comment_view(post=post, visible=False)])

    gate = _gate(client.get("/notifications").text)

    # the post page hides a removed post's sub-tags
    assert '<span class="concealed-label">Spoiler</span>' in gate
    assert "<p>Nice reply</p>" in gate


def test_notification_comment_tags_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    _page(notification_service, read=[_comment_view(tags=["nsfw"])])

    text = client.get("/notifications").text
    gate = _gate(text)

    assert '<details class="concealed concealed-nsfw">' in text
    assert '<span class="concealed-label">NSFW</span>' in gate
    assert "<p>Nice reply</p>" in gate
    assert '<li class="tag-nsfw">nsfw</li>' not in gate


def test_notification_shared_tag_label_once(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(user_id=9, user=User(id=9, username="Poster"), tags=["spoiler.frieren"])
    _page(notification_service, read=[_comment_view(post=post, tags=["spoiler.frieren"])])

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: frieren</span>' in gate


def test_notification_post_author_covered_comment_not_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(tags=["spoiler.frieren"])
    _page(notification_service, read=[_comment_view(post=post, tags=["spoiler.frieren"])])

    assert "<details" not in client.get("/notifications").text


def test_notification_post_author_uncovered_comment_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(tags=["spoiler.frieren"])
    _page(notification_service, read=[_comment_view(post=post, tags=["spoiler.oshi no ko"])])

    gate = _gate(client.get("/notifications").text)

    assert '<span class="concealed-label">Spoiler: oshi no ko</span>' in gate
    assert "<p>Nice reply</p>" in gate


def test_notification_untagged_not_gated(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    post = _post(user_id=8, user=User(id=8, username="Poster"))
    _page(notification_service, read=[_post_mention_view(post), _comment_view()])

    assert "<details" not in client.get("/notifications").text


def test_notification_comment_bookmarked(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
) -> None:
    view = _comment_view()
    post = _post(id=2, slug="def456")
    _page(notification_service, unread=[view], read=[_post_mention_view(post)])
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({3}))

    text = client.get("/notifications").text

    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in text
    assert 'action="/~anime/def456/bookmark"' in text
    bookmark_service.state.assert_awaited_once_with(
        logged_in, posts=[post], comments=[view.comment]
    )


def test_notification_post_mention_bookmarked(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
) -> None:
    _page(notification_service, read=[_post_mention_view(_post())])
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({1}))

    assert 'action="/~anime/abc123/unbookmark"' in client.get("/notifications").text


def test_notification_hidden_comment_bookmark(
    client: TestClient,
    logged_in: Viewer,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
) -> None:
    _page(notification_service, read=[_comment_view(removed_at=AT)])

    assert "bookmark-control" not in client.get("/notifications").text

    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({3}))
    text = client.get("/notifications").text
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in text
    assert 'action="/~anime/abc123/comments/cmt123/bookmark"' not in text
