"""The comment's moderation route, `/mod/{action}`, and the controls that post to it."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, CommentEdit, Post, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import (
    Thread,
)
from endless_moe.services.mod_log import LogEntry
from endless_moe.services.mod_notes import ModNoteSummary
from tests.unit.routers.pages import (
    comment_actions,
    comments_section,
)

HTMX = {"HX-Request": "true"}
DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
REMOVER = User(id=5, username="ModName")
AUTHOR = User(id=8, username="Commenter")
COMMENTS_URL = "/~anime/abc123/comments"


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant, user_id: int = 9) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _from(path: str) -> dict[str, str]:
    """Return the Referer header of a request sent from `path` on this site."""
    return {"referer": f"http://testserver{path}"}


def _comment(
    id: int, slug: str, parent_id: int | None = None, *, text_html: str = "<p>x</p>"
) -> Comment:
    return Comment(
        id=id,
        slug=slug,
        parent_id=parent_id,
        text="x",
        text_html=text_html,
        tags=[],
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        user=AUTHOR,
    )


def _thread(comments: list[Comment]) -> Thread:
    roots = build_tree(comments, {c.id: c.text_html or "" for c in comments})
    return Thread(None, flatten_tree(roots), len(comments))


def _admin(client: TestClient, auth: MagicMock) -> Viewer:
    client.cookies.set("session", "token")
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    auth.current_user.return_value = admin
    return admin


def _removed(comment: Comment, *, reason: str | None = "off topic") -> Comment:
    comment.removed_at = DELETED_AT
    comment.removed_by_id = REMOVER.id
    comment.removed_by = REMOVER
    comment.removal_reason = reason
    return comment


def _own(comment: Comment, viewer: Viewer) -> Comment:
    comment.user_id = viewer.id
    comment.user = User(id=viewer.id, username=viewer.username)
    return comment


# moderation: removal


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_comment(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    removed: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")

    response = client.post(f"/~manga/abc123/comments/K3X9QA/mod/{action}", data={"reason": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    post_service.post.assert_awaited_once_with("abc123")
    moderation_service.set_comment_removed.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="K3X9QA",
        removed=removed,
        reason="x",
        origin=Origin("testclient", "testclient"),
    )


def test_moderate_comment_htmx_visible(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment = _removed(_comment(1, "k3x9qa"), reason=None)
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX)

    comment_service.comment_html.assert_awaited_once_with(comment, holder)
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<details class="comment-itself" open>')
    assert '<p class="removed-label">Removed by ModName</p>' in response.text
    assert "<p>words</p>" in response.text
    assert "<summary>Restore</summary>" in response.text
    assert "post-log" not in response.text


@pytest.mark.parametrize(("post_tags", "gated"), [(["spoiler.frieren"], False), ([], True)])
def test_moderate_comment_htmx_reads_post_tags(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    post_tags: list[str],
    gated: bool,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    post.tags = post_tags
    comment = _removed(_comment(1, "k3x9qa"), reason=None)
    comment.tags = ["spoiler.frieren"]
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX)

    assert response.status_code == 200
    assert ('<details class="concealed">' in response.text) is gated


def test_moderate_comment_htmx_hidden_admin_deleted(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # the service is mocked: a remove-grant holder restoring a removed comment that an admin
    # deleted since gets the placeholder with the notice
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    gone = _theirs(_comment(1, "k3x9qa", text_html="<p>words</p>"))
    gone.deleted_at = DELETED_AT
    gone.admin_deleted = True
    moderation_service.set_comment_removed.return_value = gone
    comment_service.comment_html.return_value = None

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/restore", headers=HTMX)

    assert '<p class="deleted-label">Deleted by an admin</p>' in response.text
    assert '<div class="comment-text">[deleted]</div>' in response.text
    assert "words" not in response.text
    assert "appeal-link" not in response.text


def test_moderate_comment_htmx_hidden(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # the services are mocked: an actor who can't see the removed comment, as a lock-holder
    # without the remove grant will be, gets the placeholder
    moderation_service.set_comment_removed.return_value = _removed(
        _comment(1, "k3x9qa", text_html="<p>words</p>")
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX)

    assert '<div class="comment-text">[removed]</div>' in response.text
    assert "words" not in response.text
    assert "off topic" not in response.text


@pytest.mark.parametrize("headers", [{}, HTMX])
@pytest.mark.parametrize(
    "origin", ["/mod/reports?after=abc123", "/mod/mail/cv2abc34", "/~anime?sort=new"]
)
def test_moderate_comment_origin(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    headers: dict[str, str],
    origin: str,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove",
        headers={**headers, "referer": f"http://testserver{origin}"},
    )

    # checked before the htmx fragment, which targets a comment only the post page has
    if headers:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == origin
        assert "hx-retarget" not in response.headers
    else:
        assert response.status_code == 303
        assert response.headers["location"] == origin


@pytest.mark.parametrize(
    ("back", "referer"),
    [
        ("", "http://testserver/~anime/abc123"),
        ("", "http://testserver/~anime/abc123/some_title"),
        ("", None),
        ("", "http://evil.example/mod/reports"),
        ("reports", "http://testserver/mod/reports"),
        ("mail-cv2abc34", None),
    ],
)
@pytest.mark.parametrize("headers", [{}, HTMX])
def test_moderate_comment_origin_default(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    back: str,
    referer: str | None,
    headers: dict[str, str],
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove",
        data={"back": back},
        headers={**headers, "referer": referer} if referer else headers,
    )

    if headers:
        assert response.status_code == 200
        assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    else:
        assert response.status_code == 303
        assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"


def test_moderate_comment_unknown_action(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/explode").status_code == 404
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_move_unknown(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    # only posts move
    _log_in_holder(client, auth, Grant.ALL)

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/move", data={"group": "manga"})

    assert response.status_code == 404
    assert moderation_service.mock_calls == []


def test_moderate_comment_logged_out(
    client: TestClient, moderation_service: MagicMock, post: Post
) -> None:
    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove")

    assert response.headers["location"] == "/login"
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_unknown_post(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove").status_code == 404
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_removed.side_effect = NotAllowed

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove").status_code == 403


def test_moderate_comment_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_removed.side_effect = ValueError("too long")

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove").status_code == 422


def test_comment_remove_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = comments_section(client.get(post.url_path).text)

    assert '<details class="mod-control" name="mod-a">' in section
    assert "<summary>Remove</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/remove" hx-post="{COMMENTS_URL}/a/mod/remove"' in section
    assert 'maxlength="500" value="">' in section
    assert "reason-hint" not in section


def test_comment_restore_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment_service.thread.return_value = _thread([_removed(_comment(1, "a"))])

    section = comments_section(client.get(post.url_path).text)

    assert "<summary>Restore</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/restore"' in section


@pytest.mark.parametrize("grants", [(), (Grant.POST_REMOVE, Grant.POST_LOCK)])
def test_comment_remove_control_absent(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    assert "mod-control" not in comments_section(client.get(post.url_path).text)


def test_comment_remove_control_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    gone = _comment(1, "a")
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone], {1: None})), 0
    )

    assert "mod-control" not in comments_section(client.get(post.url_path).text)


# moderation: locking

LOCKED_AT = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)


def _locked(comment: Comment, *, reason: str | None = "heated") -> Comment:
    comment.locked_at = LOCKED_AT
    comment.lock_reason = reason
    return comment


@pytest.mark.parametrize(("action", "locked"), [("lock", True), ("unlock", False)])
def test_moderate_comment_lock(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    locked: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    moderation_service.set_comment_locked.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/K3X9QA/mod/{action}", data={"reason": "heated"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    moderation_service.set_comment_locked.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="K3X9QA",
        locked=locked,
        reason="heated",
        origin=Origin("testclient", "testclient"),
    )
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_lock_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    moderation_service.set_comment_locked.return_value = _locked(_comment(1, "k3x9qa"))
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert '<span class="locked-label">Locked: heated</span>' in response.text
    assert "<p>words</p>" in response.text
    assert "<summary>Unlock</summary>" in response.text


def test_moderate_comment_lock_htmx_hidden(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # a lock-holder without the remove grant locks a removed comment they can't see
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    moderation_service.set_comment_locked.return_value = _locked(
        _removed(_comment(1, "k3x9qa", text_html="<p>words</p>"))
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX)

    assert '<div class="comment-text">[removed]</div>' in response.text
    assert "words" not in response.text
    assert "Locked: heated" in response.text
    assert f'action="{COMMENTS_URL}/k3x9qa/mod/unlock"' in response.text


def test_moderate_comment_lock_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_locked.side_effect = NotAllowed

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock").status_code == 403


def test_moderate_comment_lock_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_locked.side_effect = ValueError("too long")

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock").status_code == 422


def test_comment_lock_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = comments_section(client.get(post.url_path).text)

    assert '<details class="mod-control" name="mod-a">' in section
    assert "<summary>Lock</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/lock" hx-post="{COMMENTS_URL}/a/mod/lock"' in section
    assert 'maxlength="500" value="" aria-describedby="lock-reason-hint-a">' in section
    assert (
        '<p class="form-hint" id="lock-reason-hint-a">Shown to everyone on the comment.</p>'
        in section
    )
    assert "mod/remove" not in section


def test_comment_unlock_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    comment_service.thread.return_value = _thread([_locked(_comment(1, "a"))])

    section = comments_section(client.get(post.url_path).text)

    assert "<summary>Unlock</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/unlock"' in section
    # an unlock reason is only in the moderation log
    assert "reason-hint" not in section


def test_comment_lock_control_on_hidden_removed(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    gone = _removed(_comment(1, "a"))
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone], {1: None})), 0
    )

    section = comments_section(client.get(post.url_path).text)

    assert '<div class="comment-text">[removed]</div>' in section
    assert f'action="{COMMENTS_URL}/a/mod/lock"' in section
    assert "mod/restore" not in section


@pytest.mark.parametrize("grants", [(), (Grant.POST_LOCK, Grant.COMMENT_REMOVE)])
def test_comment_lock_control_absent(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    assert "mod/lock" not in comments_section(client.get(post.url_path).text)


def test_comment_lock_control_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    gone = _comment(1, "a")
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone], {1: None})), 0
    )

    assert "mod-control" not in comments_section(client.get(post.url_path).text)


# moderation: admin deletion


def _theirs(comment: Comment) -> Comment:
    comment.user_id = AUTHOR.id
    return comment


def test_moderate_comment_delete(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    moderation_service.admin_delete_comment.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/K3X9QA/mod/delete", data={"reason": "illegal"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    moderation_service.admin_delete_comment.assert_awaited_once_with(
        actor=admin,
        post=post,
        slug="K3X9QA",
        reason="illegal",
        origin=Origin("testclient", "testclient"),
    )
    moderation_service.set_comment_removed.assert_not_awaited()
    moderation_service.set_comment_locked.assert_not_awaited()


def test_moderate_comment_delete_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    _admin(client, auth)
    gone = _theirs(_comment(1, "k3x9qa", text_html="<p>words</p>"))
    gone.deleted_at = DELETED_AT
    gone.admin_deleted = True
    moderation_service.admin_delete_comment.return_value = gone
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/delete", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    # the admin still sees it, with the deleted label and no controls left to act on it
    assert '<p class="deleted-label">Deleted by an admin · purges' in response.text
    assert "<p>words</p>" in response.text
    assert "mod/delete" not in response.text


@pytest.mark.parametrize(
    ("error", "code"),
    [(NotAllowed(), 403), (CommentNotFound("k3x9qa"), 404), (ValueError("too long"), 422)],
)
def test_moderate_comment_delete_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    post: Post,
    error: Exception,
    code: int,
) -> None:
    moderation_service.admin_delete_comment.side_effect = error

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/delete").status_code == code


def test_comment_admin_delete_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    comment_service.thread.return_value = _thread([_theirs(_comment(1, "a"))])

    section = comments_section(client.get(post.url_path).text)

    assert '<details class="delete-control admin-delete" name="mod-a">' in section
    assert "<p>This can't be undone.</p>" in section
    assert f'action="{COMMENTS_URL}/a/mod/delete" hx-post="{COMMENTS_URL}/a/mod/delete"' in section
    assert 'id="delete-reason-a" name="reason" type="text" maxlength="500"' in section
    assert '<button class="btn btn-danger" type="submit">Delete this comment</button>' in section


def test_comment_admin_delete_control_on_removed(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    comment_service.thread.return_value = _thread([_theirs(_removed(_comment(1, "a")))])

    assert f'action="{COMMENTS_URL}/a/mod/delete"' in comments_section(
        client.get(post.url_path).text
    )


def test_comment_admin_delete_control_absent_for_all_grant(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    comment_service.thread.return_value = _thread([_theirs(_comment(1, "a"))])

    section = comments_section(client.get(post.url_path).text)

    assert f"{COMMENTS_URL}/a/mod/remove" in section
    assert "mod/delete" not in section


def test_comment_admin_delete_control_absent_on_own(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    comment = _comment(1, "a")
    comment.user_id = admin.id
    comment_service.thread.return_value = _thread([comment])

    section = comments_section(client.get(post.url_path).text)

    assert "mod/delete" not in section
    # the author's own control
    assert f'action="{COMMENTS_URL}/a/delete"' in section


def test_comment_admin_delete_control_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    gone = _theirs(_comment(1, "a"))
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([gone])

    section = comments_section(client.get(post.url_path).text)

    assert "Deleted · purges" in section
    assert "mod/delete" not in section


# notes about users

NOTE_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


SPAM_NOTE = ModNoteSummary(2, "spam_warning", "Spam warning", "links to spam", NOTE_AT)


def _by(comment: Comment, user: User | Viewer) -> Comment:
    comment.user_id = user.id
    comment.user = user if isinstance(user, User) else User(id=user.id, username=user.username)
    return comment


def test_comment_note_badge_and_control(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    section = comment_actions(client.get(post.url_path).text, "k3x9qa")

    header = section[section.index('<summary class="comment-header">') : section.index("<time")]
    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot">' in header
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/Commenter"' in header
    assert '<span class="mod-note-badge-more">+1</span>' in header
    assert (
        '<details id="mod-note-control-comment-k3x9qa" class="mod-note-control"'
        ' name="mod-k3x9qa">' in section
    )
    assert 'hx-post="/mod/notes/Commenter"' in section
    assert 'hx-target="closest details"' in section
    assert '<input type="hidden" name="post" value="abc123">' in section
    assert '<input type="hidden" name="comment" value="k3x9qa">' in section


MOD_MENU = '<details class="comment-mod-menu" name="actions-a">'


def test_mod_menu_holds_mod_controls(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(
        client,
        auth,
        Grant.COMMENT_REMOVE,
        Grant.COMMENT_LOCK,
        Grant.USER_BAN,
        Grant.USER_MOD_NOTES,
    )
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    article = comment_actions(client.get(post.url_path).text, "a")

    menu = article.index(MOD_MENU)
    assert "<summary>Mod</summary>" in article[menu:]
    for marker in (
        'class="mod-control" name="mod-a"',
        'class="mod-note-control" name="mod-a"',
        'class="ban-link"',
    ):
        assert article.index(marker) > menu
    assert article.index('class="comment-reply"') < menu
    assert article.index('class="report-control"') < menu


def test_mod_menu_holds_distinguish(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment_service.thread.return_value = _thread([_own(_comment(1, "a"), holder)])

    article = comment_actions(client.get(post.url_path).text, "a")

    assert article.index('class="distinguish-control"') > article.index(MOD_MENU)


def test_mod_menu_holds_versions(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    edit = CommentEdit(
        comment_id=1, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    roots = build_tree([_comment(1, "a")], {1: "<p>x</p>"}, {1: [edit]})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    article = comment_actions(client.get(post.url_path).text, "a")

    assert article.index('<details class="edit-versions" name="mod-a">') > article.index(MOD_MENU)


def test_mod_menu_on_hidden_removed_comment(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    roots = build_tree([_removed(_comment(1, "a"))], {1: None})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)

    article = comment_actions(client.get(post.url_path).text, "a")

    assert MOD_MENU in article
    assert "<summary>Lock</summary>" in article


def test_no_mod_menu_without_grants(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    assert "comment-mod-menu" not in comments_section(client.get(post.url_path).text)


def test_comment_note_empty_slot(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])

    text = client.get(post.url_path).text

    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot"></span>' in text


def test_comment_notes_absent_for_member(
    client: TestClient,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    text = client.get(post.url_path).text

    for marker in ("mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in text


def test_comment_notes_absent_when_hidden(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    hidden = _removed(_by(_comment(1, "k3x9qa"), AUTHOR))
    roots = build_tree([hidden], {hidden.id: None})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    text = comments_section(client.get(post.url_path).text)

    assert '<span class="comment-author">[removed]</span>' in text
    assert "mod-note-badge" not in text
    assert "Add mod note" not in text


def test_comment_notes_absent_for_deleted_author(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    gone = User(id=8, username=None, deleted_at=DELETED_AT)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), gone)])
    mod_note_service.summaries.return_value = {8: SPAM_NOTE}

    text = comments_section(client.get(post.url_path).text)

    assert "mod-note-badge" not in text
    assert "Add mod note" not in text


def test_comment_note_control_admin_on_deleted_comment(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    gone = _by(_comment(1, "k3x9qa"), AUTHOR)
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([gone])

    section = comment_actions(client.get(post.url_path).text, "k3x9qa")

    assert (
        '<details id="mod-note-control-comment-k3x9qa" class="mod-note-control"'
        ' name="mod-k3x9qa">' in section
    )
    assert '<input type="hidden" name="comment" value="k3x9qa">' in section


def test_moderate_comment_htmx_has_badge(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_LOCK, Grant.USER_MOD_NOTES)
    moderation_service.set_comment_locked.return_value = _locked(_by(_comment(1, "k3x9qa"), AUTHOR))
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    text = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {AUTHOR.id})
    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot">' in text
    assert (
        '<details id="mod-note-control-comment-k3x9qa" class="mod-note-control"'
        ' name="mod-k3x9qa">' in text
    )


# bans

COMMENT_BAN_LINK = (
    '<a class="ban-link" href="/mod/bans/Commenter?post=abc123&amp;comment=k3x9qa">Ban</a>'
)


def test_comment_ban_link(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])

    section = comment_actions(client.get(post.url_path).text, "k3x9qa")

    assert COMMENT_BAN_LINK in section
    assert "Add mod note" not in section


@pytest.mark.parametrize("grants", [(), (Grant.USER_MOD_NOTES, Grant.COMMENT_REMOVE)])
def test_comment_ban_link_absent_without_grant(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])

    assert "/mod/bans" not in client.get(post.url_path).text


def test_comment_ban_link_absent_when_hidden(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    hidden = _removed(_by(_comment(1, "k3x9qa"), AUTHOR))
    roots = build_tree([hidden], {hidden.id: None})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)

    text = comments_section(client.get(post.url_path).text)

    assert "/mod/bans" not in text


def test_comment_ban_link_absent_for_deleted_author(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    gone = User(id=8, username=None, deleted_at=DELETED_AT)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), gone)])

    text = comments_section(client.get(post.url_path).text)

    assert "/mod/bans" not in text


def test_moderate_comment_htmx_has_ban_link(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK, Grant.USER_BAN)
    moderation_service.set_comment_locked.return_value = _locked(_by(_comment(1, "k3x9qa"), AUTHOR))

    text = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX).text

    assert COMMENT_BAN_LINK in text


# distinguishing


@pytest.mark.parametrize(
    ("action", "data", "distinguished_as"),
    [
        ("distinguish", {}, DistinguishedAs.MODERATOR),
        ("distinguish", {"as": "admin", "reason": "ignored"}, DistinguishedAs.ADMIN),
        ("undistinguish", {"as": "admin"}, None),
    ],
)
def test_moderate_comment_distinguish(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    data: dict[str, str],
    distinguished_as: DistinguishedAs | None,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    moderation_service.set_comment_distinguished.return_value = _comment(1, "k3x9qa")

    response = client.post(f"/~manga/abc123/comments/K3X9QA/mod/{action}", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    post_service.post.assert_awaited_once_with("abc123")
    moderation_service.set_comment_distinguished.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="K3X9QA",
        distinguished_as=distinguished_as,
        origin=Origin("testclient", "testclient"),
    )
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_distinguish_bad_value(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH)

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/distinguish", data={"as": "Admin"})

    assert response.status_code == 422
    moderation_service.set_comment_distinguished.assert_not_awaited()


@pytest.mark.parametrize(("error", "code"), [(NotAllowed(), 403), (CommentNotFound("k3x9qa"), 404)])
def test_moderate_comment_distinguish_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    post: Post,
    error: Exception,
    code: int,
) -> None:
    moderation_service.set_comment_distinguished.side_effect = error

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/distinguish").status_code == code


def test_moderate_comment_distinguish_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment = _own(_comment(1, "k3x9qa", text_html="<p>words</p>"), holder)
    comment.distinguished_as = "moderator"
    moderation_service.set_comment_distinguished.return_value = comment
    mod_log_service.post_log.return_value = [
        LogEntry(
            slug="ent111",
            created_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
            action="comment_distinguished",
            actor=User(id=holder.id, username=holder.username),
            is_op=False,
            description="marked a comment as official (Moderator)",
            reason=None,
            redact_slug=None,
            post=None,
            target_user=None,
            comment=comment,
        )
    ]

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/distinguish", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    text = response.text
    assert text.lstrip().startswith(
        '<details class="comment-itself official official-moderator" open>'
    )
    assert '<span class="official-label official-moderator">Moderator</span>' in text
    assert "mod/undistinguish" in text
    log = text[text.index('<section id="post-log" class="post-log" hx-swap-oob="true">') :]
    assert '<a href="#comment-k3x9qa">a comment</a>' in log
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


def _comment_distinguish_form(action: str, value: str | None, word: str) -> str:
    url = f"{COMMENTS_URL}/a/mod/{action}"
    hidden = f'\n    <input type="hidden" name="as" value="{value}">' if value else ""
    return (
        f'<form class="distinguish-control" method="post" action="{url}" hx-post="{url}"'
        f' hx-target="this" hx-swap="outerHTML" hx-status:4xx="swap:none"'
        f' hx-status:5xx="swap:none" hx-status:422="swap:outerHTML"'
        f' hx-status:429="swap:outerHTML" hx-disable="find [type=submit]">'
        f'{hidden}\n    <button type="submit">{word}</button>\n  </form>'
    )


def test_comment_distinguish_control_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment_service.thread.return_value = _thread([_own(_comment(1, "a"), holder)])

    section = comments_section(client.get(post.url_path).text)

    assert _comment_distinguish_form("distinguish", "moderator", "Distinguish") in section
    assert "as admin" not in section
    assert "undistinguish" not in section


def test_comment_distinguish_control_admin(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    comment_service.thread.return_value = _thread([_own(_comment(1, "a"), admin)])

    section = comments_section(client.get(post.url_path).text)

    assert (
        _comment_distinguish_form("distinguish", "moderator", "Distinguish as moderator") in section
    )
    assert _comment_distinguish_form("distinguish", "admin", "Distinguish as admin") in section


@pytest.mark.parametrize("own", [True, False])
def test_comment_distinguish_control_absent(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post, own: bool
) -> None:
    # a holder on someone else's comment; the author without the grant
    viewer = _log_in_holder(client, auth, *(() if own else (Grant.DISTINGUISH,)))
    comment = _own(_comment(1, "a"), viewer) if own else _theirs(_comment(1, "a"))
    comment_service.thread.return_value = _thread([comment])

    assert "distinguish" not in comments_section(client.get(post.url_path).text)


def test_comment_undistinguish_control_author(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    marked = _own(_comment(1, "a"), holder)
    marked.distinguished_as = "moderator"
    comment_service.thread.return_value = _thread([marked])

    section = comments_section(client.get(post.url_path).text)

    assert _comment_distinguish_form("undistinguish", None, "Undistinguish") in section
    assert "mod/distinguish" not in section


def test_comment_undistinguish_control_admin_on_others(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    marked = _theirs(_comment(1, "a"))
    marked.distinguished_as = "moderator"
    comment_service.thread.return_value = _thread([marked])

    section = comments_section(client.get(post.url_path).text)

    assert _comment_distinguish_form("undistinguish", None, "Undistinguish") in section
    assert "mod/distinguish" not in section


def test_comment_undistinguish_control_absent_for_former_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    viewer = _log_in_holder(client, auth)
    marked = _own(_comment(1, "a"), viewer)
    marked.distinguished_as = "moderator"
    comment_service.thread.return_value = _thread([marked])

    section = comments_section(client.get(post.url_path).text)

    assert "distinguish-control" not in section
    assert '<span class="official-label official-moderator">Moderator</span>' in section


def test_comment_distinguish_controls_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    marked = _theirs(_comment(1, "a"))
    marked.distinguished_as = "moderator"
    marked.deleted_at = DELETED_AT
    own = _own(_comment(2, "b"), admin)
    own.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([marked, own])

    section = comments_section(client.get(post.url_path).text)

    assert "distinguish-control" not in section
    # the admin still sees the deleted comment, with its mark
    assert '<span class="official-label official-moderator">Moderator</span>' in section


@pytest.mark.parametrize(
    ("action", "method", "hint"),
    [
        ("remove", "set_comment_removed", False),
        ("restore", "set_comment_removed", False),
        ("lock", "set_comment_locked", True),
        ("unlock", "set_comment_locked", False),
        ("delete", "admin_delete_comment", False),
    ],
)
def test_moderate_comment_htmx_invalid_reason(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    method: str,
    hint: bool,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=9, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    getattr(moderation_service, method).side_effect = ValueError(
        "Reasons can't contain line breaks or control characters."
    )

    response = client.post(
        f"{COMMENTS_URL}/K3X9QA/mod/{action}", data={"reason": "a\tb"}, headers=HTMX
    )

    assert response.status_code == 422
    text = response.text
    path = f"{COMMENTS_URL}/K3X9QA/mod/{action}"
    assert text.lstrip().startswith(
        f'<form id="{action}-form-k3x9qa" method="post" action="{path}" hx-post="{path}"'
    )
    described = f"{action}-reason-hint-k3x9qa " if hint else ""
    assert (
        f'id="{action}-reason-k3x9qa" name="reason" type="text" maxlength="500" value="a\tb"'
        f' aria-invalid="true" aria-describedby="{described}{action}-reason-error-k3x9qa">'
    ) in text
    assert (
        f'<p class="form-error" id="{action}-reason-error-k3x9qa">'
        "Reasons can&#39;t contain line breaks or control characters.</p>"
    ) in text
    assert "<html" not in text


def test_moderate_comment_invalid_reason_no_js(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.side_effect = ValueError("Bad reason.")

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", data={"reason": "a\tb"})

    # the error page, as before
    assert response.status_code == 422
    assert "<html" in response.text


# actions on comment entries: the bookmarks page's Comments tab and the user page's

ENTRY_PAGES = [
    "/bookmarks?type=comment&after=1734567890123456",
    "/user/SomeOne?type=comment&after=1734567890123456",
]


@pytest.mark.parametrize(
    ("post_user_id", "headers", "gated"),
    [
        # the post's gate, which entry pages add unless the viewer wrote the post
        *((7, _from(page), True) for page in ENTRY_PAGES),
        *((9, _from(page), False) for page in ENTRY_PAGES),
        # the post page gates the post instead
        (7, {}, False),
    ],
)
def test_moderate_comment_htmx_entry_page_gate(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    post_user_id: int,
    headers: dict[str, str],
    gated: bool,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    post.tags = ["spoiler.frieren"]
    post.user_id = post_user_id
    moderation_service.set_comment_removed.return_value = _removed(_comment(1, "k3x9qa"))
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers={**HTMX, **headers})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert ('<details class="concealed">' in response.text) is gated
    assert "<p>words</p>" in response.text


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_moderate_comment_distinguish_htmx_from_entry_page(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    post: Post,
    page: str,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment = _own(_comment(1, "k3x9qa", text_html="<p>words</p>"), holder)
    comment.distinguished_as = "moderator"
    moderation_service.set_comment_distinguished.return_value = comment

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/distinguish", headers={**HTMX, **_from(page)}
    )

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert "mod/undistinguish" in response.text
    # entry pages have no post log
    assert "post-log" not in response.text
    mod_log_service.post_log.assert_not_awaited()


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_moderate_comment_from_entry_page(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post, page: str
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=_from(page))

    assert response.status_code == 303
    assert response.headers["location"] == page
