import re
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, CommentEdit, Group, Post, PostEdit, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import (
    Thread,
)
from endless_moe.services.mod_log import LogEntry
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import (
    PostEditInvalid,
    PostingRestricted,
)
from endless_moe.services.reports import ItemReports, ReportView
from tests.unit.routers.pages import (
    LISTING_BACK,
    comment_actions,
    comments_section,
    form_part,
    hx_form,
    listing_item,
    listing_row,
    mod_tools,
    post_actions,
)

HTMX = {"HX-Request": "true"}
DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def _admin_deleted_post(make_post: Callable[..., Post], *, admin: bool = True) -> Post:
    post = make_post(title="Secret title", text="x", tags=["secret-tag"])
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post.admin_deleted = admin
    return post


REMOVER = User(id=5, username="ModName")


def _removed_post(make_post: Callable[..., Post], *, reason: str | None = "spam") -> Post:
    post = make_post(
        title="Secret title", link="https://example.com/secret", text="x", tags=["secret-tag"]
    )
    post.removed_at = DELETED_AT
    post.removed_by_id = REMOVER.id
    post.removed_by = REMOVER
    post.removal_reason = reason
    return post


GRANT_EDIT_URL = "/~anime/abc123/mod-edit"


def _grant_section(text: str) -> str:
    start = text.index('<details class="grant-edit-control"')
    return text[start : text.index("</details>", start)]


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant, user_id: int = 9) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_grant_edit_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post(GRANT_EDIT_URL, data={"title": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.edit_post_by_grant.assert_not_awaited()


def test_grant_edit(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    user = _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post(title="New")

    # the group in the URL is ignored: the post is found by slug
    response = client.post(
        "/~manga/ABC123/mod-edit", data={"title": "New", "tags": "a\nb", "reason": "why"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123/new"
    post_service.edit_post_by_grant.assert_awaited_once_with(
        actor=user,
        slug="ABC123",
        title="New",
        tags="a\nb",
        reason="why",
        origin=Origin("testclient", "testclient"),
    )


def test_grant_edit_htmx_tags_only_swaps_article(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.EDIT_TAGS)
    post = make_post(tags=["frieren"])
    post_service.edit_post_by_grant.return_value = post

    response = client.post(GRANT_EDIT_URL, data={"tags": "frieren"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post">')
    assert "<li>frieren</li>" in response.text
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


def test_grant_edit_htmx_with_title_redirects(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post()

    response = client.post(GRANT_EDIT_URL, data={"title": "New", "tags": "a"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~anime/abc123/ngnl_season_2_announced"


def test_grant_edit_absent_fields_are_none(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post()

    client.post(GRANT_EDIT_URL)

    assert post_service.edit_post_by_grant.await_args is not None
    kwargs = post_service.edit_post_by_grant.await_args.kwargs
    assert (kwargs["title"], kwargs["tags"], kwargs["reason"]) == (None, None, "")


def test_grant_edit_invalid_htmx(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed", "reason": "my reason"}, {"tags": "Bad tags."}
    )

    response = client.post(GRANT_EDIT_URL, data={"tags": "typed"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="grant-edit-form-post"')
    assert 'hx-post="/~anime/abc123/mod-edit"' in response.text
    assert ">typed</textarea>" in response.text
    assert "Bad tags." in response.text
    assert 'value="my reason"' in response.text
    # only the submitted fields
    assert 'name="title"' not in response.text
    assert "<html" not in response.text


def test_grant_edit_invalid_no_js(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"title": "", "reason": ""}, {"title": "Bad title."}
    )

    response = client.post(GRANT_EDIT_URL, data={"title": ""})

    assert response.status_code == 422
    assert "<html" in response.text
    section = _grant_section(response.text)
    assert section.startswith('<details class="grant-edit-control" name="actions-post" open>')
    assert "Bad title." in section
    assert 'name="tags"' not in section


@pytest.mark.parametrize(
    ("error", "status_code"), [(PostNotFound("abc123"), 404), (NotAllowed(), 403)]
)
def test_grant_edit_refused(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    error: Exception,
    status_code: int,
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = error

    assert client.post(GRANT_EDIT_URL, data={"title": "x"}).status_code == status_code


@pytest.mark.parametrize(
    ("grants", "user_id", "title", "tags"),
    [
        ((Grant.ALL,), 9, True, True),
        ((Grant.EDIT_TAGS,), 9, False, True),
        ((Grant.EDIT_TITLE,), 9, True, False),
    ],
)
def test_grant_edit_control_fields(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
    user_id: int,
    title: bool,
    tags: bool,
) -> None:
    _log_in_holder(client, auth, *grants, user_id=user_id)
    post = make_post(tags=["a", "b"])
    post.user_id = 7
    post_service.post.return_value = post

    section = _grant_section(client.get(post.url_path).text)

    assert section.startswith('<details class="grant-edit-control" name="actions-post">')
    assert "<summary>Change tags or title</summary>" in section
    assert 'action="/~anime/abc123/mod-edit"' in section
    assert ('name="title"' in section) is title
    assert ('value="NGNL season 2 announced"' in section) is title
    assert ('name="tags"' in section) is tags
    assert (">a\nb</textarea>" in section) is tags
    assert 'name="reason"' in section
    assert "Shown in the moderation log, not the post log." in section


@pytest.mark.parametrize("grant", list(Grant))
def test_grant_edit_control_absent_on_own_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grant: Grant,
) -> None:
    # on their own post a holder uses the author's form
    _log_in_holder(client, auth, grant, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "grant-edit-control" not in text
    assert 'class="edit-control"' in text


@pytest.mark.parametrize("logged_in_as", [None, "member"])
def test_grant_edit_control_absent_without_grants(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in_as: str | None,
) -> None:
    if logged_in_as is not None:
        _log_in_holder(client, auth)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "grant-edit-control" not in text
    assert "/mod-edit" not in text


def test_grant_edit_control_absent_on_deleted_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>text</p>", [], 0)

    assert "grant-edit-control" not in client.get(post.url_path).text


def _log_entry(**overrides: object) -> LogEntry:
    values: dict[str, object] = {
        "slug": "ent111",
        "created_at": datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
        "action": "post_tags_edited",
        "actor": User(id=8, username="Helper"),
        "is_op": False,
        "description": "added tag 'spoilers'",
        "reason": None,
        "redact_slug": "ent111",
        "post": None,
        "target_user": None,
    }
    return LogEntry(**(values | overrides))  # type: ignore[arg-type]


# moderation: removal

MOD_ORIGIN = Origin("testclient", "testclient")


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    removed: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post(f"/~manga/ABC123/mod/{action}", data={"reason": "spam"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_removed.assert_awaited_once_with(
        actor=holder, slug="ABC123", removed=removed, reason="spam", origin=MOD_ORIGIN
    )


def test_moderate_post_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post("/~anime/abc123/mod/remove", headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


@pytest.mark.parametrize("headers", [{}, HTMX])
@pytest.mark.parametrize(
    ("action", "origin"),
    [("lock", "/mod/reports?after=abc123"), ("restore", "/mod/mail/cv2abc34")],
)
def test_moderate_post_origin_mod_page(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    headers: dict[str, str],
    action: str,
    origin: str,
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE, Grant.POST_LOCK)
    moderation_service.set_post_locked.return_value = make_post()
    moderation_service.set_post_removed.return_value = make_post()

    response = client.post(
        f"/~anime/abc123/mod/{action}", data={"reason": ""}, headers={**headers, **_from(origin)}
    )

    # see_other: a 303, or an htmx redirect; never the post
    if headers:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == origin
    else:
        assert response.status_code == 303
        assert response.headers["location"] == origin


@pytest.mark.parametrize(
    ("back", "referer"),
    [
        ("", "http://testserver/~anime/abc123"),
        ("", "http://testserver//evil.example"),
        ("", "https://evil.example/"),
        ("", "http://testserver/\\evil"),
        ("", "http://user@testserver/"),
        ("", "http://testserver.evil.example/~anime"),
        ("", "http://testserver/~anime?sort=junk"),
        # a non-empty back that fails gives no origin, never the Referer's
        ("//evil.example", "http://testserver/~anime?sort=new"),
        ("item", "http://testserver/~anime?sort=new"),
        ("mail-cv2abc34", None),
    ],
)
def test_moderate_post_origin_ignored(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    back: str,
    referer: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post(
        "/~anime/abc123/mod/remove",
        data={"back": back},
        headers={"referer": referer} if referer else {},
    )

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_moderate_post_unknown_action(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)

    assert client.post("/~anime/abc123/mod/explode").status_code == 404
    moderation_service.set_post_removed.assert_not_awaited()


def test_moderate_post_logged_out(client: TestClient, moderation_service: MagicMock) -> None:
    response = client.post("/~anime/abc123/mod/remove")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    moderation_service.set_post_removed.assert_not_awaited()


def test_moderate_post_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_removed.side_effect = NotAllowed

    assert client.post("/~anime/abc123/mod/remove").status_code == 403


def test_moderate_post_not_found(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_removed.side_effect = PostNotFound("abc123")

    assert client.post("/~anime/abc123/mod/remove").status_code == 404


def test_moderate_post_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_removed.side_effect = ValueError("Reasons may be at most 500.")

    response = client.post("/~anime/abc123/mod/remove", data={"reason": "a" * 501})

    assert response.status_code == 422


POST_NOTE_CONTROL = (
    '<details id="mod-note-control-post-abc123" class="mod-note-control" name="mod-post-abc123">'
)


@pytest.mark.parametrize("grants", [(), (Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK)])
def test_mod_tools_absent_for_member(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    post = make_post()
    post_service.post.return_value = post

    assert 'class="post-mod-menu"' not in client.get(post.url_path).text


def test_mod_tools_absent_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.post.return_value = post

    assert 'class="post-mod-menu"' not in client.get(post.url_path).text


def test_mod_tools_absent_on_deleted_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert 'class="post-mod-menu"' not in client.get(post.url_path).text


def test_mod_tools_remove(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert "<summary>Remove</summary>" in tools
    path = "/~anime/abc123/mod/remove"
    form = f'<form id="remove-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {hx_form(path)}>" in tools
    assert 'name="reason" type="text" maxlength="500"' in tools
    assert '<button class="btn btn-primary" type="submit">Remove</button>' in tools


def test_mod_tools_restore_on_hidden_removed_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    tools = mod_tools(client.get("/~anime/abc123").text)

    assert "<summary>Restore</summary>" in tools
    assert 'action="/~anime/abc123/mod/restore"' in tools


# moderation: locking


@pytest.mark.parametrize(("action", "locked"), [("lock", True), ("unlock", False)])
def test_moderate_post_lock(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    locked: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    moderation_service.set_post_locked.return_value = post

    response = client.post(f"/~manga/ABC123/mod/{action}", data={"reason": "heated"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_locked.assert_awaited_once_with(
        actor=holder, slug="ABC123", locked=locked, reason="heated", origin=MOD_ORIGIN
    )
    moderation_service.set_post_removed.assert_not_awaited()


def test_moderate_post_lock_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_locked.side_effect = NotAllowed

    assert client.post("/~anime/abc123/mod/lock").status_code == 403


def test_moderate_post_lock_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_locked.side_effect = ValueError("Reasons may be at most 500.")

    assert client.post("/~anime/abc123/mod/lock").status_code == 422


def test_mod_tools_lock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert "<summary>Lock comments</summary>" in tools
    path = "/~anime/abc123/mod/lock"
    form = f'<form id="lock-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {hx_form(path)}>" in tools
    assert '<button class="btn btn-primary" type="submit">Lock comments</button>' in tools
    assert "Remove" not in tools


def test_mod_tools_unlock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post.locked_at = DELETED_AT
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert "<summary>Unlock comments</summary>" in tools
    assert 'action="/~anime/abc123/mod/unlock"' in tools


def test_mod_tools_remove_and_lock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE, Grant.POST_LOCK)
    post = make_post()
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert 'action="/~anime/abc123/mod/remove"' in tools
    assert 'action="/~anime/abc123/mod/lock"' in tools
    # labels and fields keep distinct ids
    assert 'id="remove-reason-post-abc123"' in tools
    assert 'id="lock-reason-post-abc123"' in tools


def test_mod_tools_lock_on_hidden_removed_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    # a lock-holder can't see the removed post, and can still lock it
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text
    tools = mod_tools(text)

    assert "Secret title" not in text
    assert 'action="/~anime/abc123/mod/lock"' in tools
    assert "restore" not in tools


def test_mod_tools_lock_absent_on_deleted_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post.deleted_at = DELETED_AT
    post.locked_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert 'class="post-mod-menu"' not in text
    # a deleted post's comments are closed, locked or not
    assert "Comments are locked." not in text


# moderation: admin deletion


def _log_in_admin(client: TestClient, auth: MagicMock) -> Viewer:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = admin
    return admin


def test_moderate_post_delete(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    post.deleted_at = DELETED_AT
    moderation_service.admin_delete_post.return_value = post

    response = client.post("/~manga/ABC123/mod/delete", data={"reason": "illegal"})

    assert response.status_code == 303
    # slugless now that it's deleted
    assert response.headers["location"] == "/~anime/abc123"
    moderation_service.admin_delete_post.assert_awaited_once_with(
        actor=admin, slug="ABC123", reason="illegal", origin=MOD_ORIGIN
    )
    moderation_service.set_post_removed.assert_not_awaited()
    moderation_service.set_post_locked.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "code"),
    [(NotAllowed(), 403), (PostNotFound("abc123"), 404), (ValueError("too long"), 422)],
)
def test_moderate_post_delete_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    code: int,
) -> None:
    moderation_service.admin_delete_post.side_effect = error

    assert client.post("/~anime/abc123/mod/delete").status_code == code


def test_mod_tools_delete_for_admin(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_admin(client, auth)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert '<details class="delete-control admin-delete" name="mod-post-abc123">' in tools
    assert "<p>This can't be undone.</p>" in tools
    path = "/~anime/abc123/mod/delete"
    form = f'<form id="delete-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {hx_form(path)}>" in tools
    assert 'id="delete-reason-post-abc123" name="reason" type="text" maxlength="500"' in tools
    assert '<button class="btn btn-danger" type="submit">Delete this post</button>' in tools


def test_mod_tools_delete_absent_for_all_grant(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert "mod/remove" in tools
    assert "mod/delete" not in tools


def test_mod_tools_delete_absent_on_own_post(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    post.user_id = admin.id
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "mod/delete" not in text
    # the author's own control
    assert 'action="/~anime/abc123/delete"' in text


def test_mod_tools_admin_on_deleted_post_note_only(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post = make_post()
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert POST_NOTE_CONTROL in tools
    for action in ("mod/delete", "mod/remove", "mod/lock"):
        assert action not in tools


def test_mod_menu_after_report(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(
        client, auth, Grant.POST_REMOVE, Grant.POST_LOCK, Grant.USER_BAN, Grant.USER_MOD_NOTES
    )
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    text = client.get(post.url_path).text
    actions = post_actions(text)
    tools = mod_tools(text)

    assert actions.index('<details class="report-control"') < actions.index(
        '<details class="post-mod-menu" name="actions-post">'
    )
    assert '<summary>Mod</summary>\n<div class="post-mod-actions">' in tools
    order = [
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Remove</summary>',
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Lock comments</summary>',
        POST_NOTE_CONTROL,
        BAN_LINK,
    ]
    positions = [tools.index(item) for item in order]
    assert positions == sorted(positions)
    assert "post-mod-tools" not in text
    # the sidebar's Moderation section is the only one
    assert text.count("<h2>Moderation</h2>") == 1


def test_mod_menu_admin_on_others_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    tools = mod_tools(client.get(post.url_path).text)

    order = [
        _distinguish_form("undistinguish", None, "Undistinguish"),
        '<details class="edit-versions" name="mod-post-abc123">',
        '<details class="delete-control admin-delete" name="mod-post-abc123">',
    ]
    positions = [tools.index(item) for item in order]
    assert positions == sorted(positions)


def test_mod_menu_own_post_distinguish(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish") in tools


def test_post_actions_no_mod_menu_for_member(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth)
    post = make_post()
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<details class="report-control" name="actions-post">' in post_actions(text)
    assert "post-mod-menu" not in text
    assert "<summary>Mod</summary>" not in text


def _authored(post: Post, user_id: int, username: str) -> Post:
    post.user_id = user_id
    post.user = User(id=user_id, username=username)
    return post


def test_post_note_control_for_holder(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {8})
    assert '<span id="mod-note-badge-post-abc123" class="mod-note-badge-slot"></span>' in text
    tools = mod_tools(text)
    assert POST_NOTE_CONTROL in tools
    assert 'hx-post="/mod/notes/B"' in tools
    assert 'hx-target="closest details"' in tools
    assert '<input type="hidden" name="post" value="abc123">' in tools
    assert 'name="comment"' not in tools
    # the holder has no other moderation grant
    assert "mod/remove" not in tools


def test_post_note_control_on_removed_post_holder_sees(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES, Grant.POST_REMOVE)
    post = _authored(_removed_post(make_post), 8, "B")
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert POST_NOTE_CONTROL in tools
    assert '<input type="hidden" name="post" value="abc123">' in tools


# bans

BAN_LINK = '<a class="ban-link" href="/mod/bans/B?post=abc123">Ban</a>'


def test_post_ban_link(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert BAN_LINK in tools
    # the holder has no other moderation grant
    assert "Add mod note" not in tools
    assert "mod/remove" not in tools


@pytest.mark.parametrize("grants", [(), (Grant.USER_MOD_NOTES, Grant.POST_REMOVE)])
def test_no_ban_link_without_grant(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    assert "/mod/bans" not in client.get(post.url_path).text


def test_no_ban_link_for_deleted_author(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    post = make_post()
    post.user_id = 8
    post.user = User(id=8, username=None, deleted_at=DELETED_AT)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "/mod/bans" not in text
    assert 'class="post-mod-menu"' not in text


def test_no_ban_link_on_hidden_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    # removed, and the holder lacks the remove grant
    _log_in_holder(client, auth, Grant.USER_BAN)
    post = _authored(_removed_post(make_post), 8, "B")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert "/mod/bans" not in text
    assert 'class="post-mod-menu"' not in text


# distinguishing


@pytest.mark.parametrize(
    ("data", "distinguished_as"),
    [
        ({}, DistinguishedAs.MODERATOR),
        ({"as": "moderator"}, DistinguishedAs.MODERATOR),
        ({"as": "admin", "reason": "ignored"}, DistinguishedAs.ADMIN),
    ],
)
def test_distinguish_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    data: dict[str, str],
    distinguished_as: DistinguishedAs,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    post = make_post()
    moderation_service.set_post_distinguished.return_value = post

    response = client.post("/~manga/ABC123/mod/distinguish", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_distinguished.assert_awaited_once_with(
        actor=holder, slug="ABC123", distinguished_as=distinguished_as, origin=MOD_ORIGIN
    )


def test_undistinguish_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    moderation_service.set_post_distinguished.return_value = post

    response = client.post("/~anime/abc123/mod/undistinguish", data={"as": "admin"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_distinguished.assert_awaited_once_with(
        actor=admin, slug="abc123", distinguished_as=None, origin=MOD_ORIGIN
    )
    moderation_service.set_post_removed.assert_not_awaited()


def test_distinguish_post_bad_value(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH)

    response = client.post("/~anime/abc123/mod/distinguish", data={"as": "owner"})

    assert response.status_code == 422
    moderation_service.set_post_distinguished.assert_not_awaited()


@pytest.mark.parametrize(("error", "code"), [(NotAllowed(), 403), (PostNotFound("abc123"), 404)])
def test_distinguish_post_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    code: int,
) -> None:
    moderation_service.set_post_distinguished.side_effect = error

    assert client.post("/~anime/abc123/mod/distinguish").status_code == code


def _distinguished_post(
    make_post: Callable[..., Post], value: str = "moderator", **overrides: object
) -> Post:
    post = make_post(**overrides)
    post.user_id = 7
    post.distinguished_as = value
    return post


def _distinguish_form(action: str, value: str | None, word: str) -> str:
    hidden = f'\n  <input type="hidden" name="as" value="{value}">' if value else ""
    path = f"/~anime/abc123/mod/{action}"
    return (
        f'<form class="distinguish-control" method="post" action="{path}" {hx_form(path)}>'
        f'{hidden}\n  <button type="submit">{word}</button>\n</form>'
    )


def test_post_distinguish_control_holder(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish") in tools
    assert "as admin" not in tools
    assert "undistinguish" not in tools


def test_post_distinguish_control_admin(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    post.user_id = admin.id
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish as moderator") in tools
    assert _distinguish_form("distinguish", "admin", "Distinguish as admin") in tools


@pytest.mark.parametrize(("grants", "user_id"), [((Grant.DISTINGUISH,), 9), ((), 7)])
def test_post_distinguish_control_absent(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
    user_id: int,
) -> None:
    # a holder on someone else's post; the author without the grant
    _log_in_holder(client, auth, *grants, user_id=user_id)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "distinguish" not in text


def test_post_undistinguish_control_author(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert _distinguish_form("undistinguish", None, "Undistinguish") in mod_tools(text)
    assert "mod/distinguish" not in text


def test_post_undistinguish_control_admin_in_mod_menu(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_admin(client, auth)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert _distinguish_form("undistinguish", None, "Undistinguish") in mod_tools(text)
    assert "mod/distinguish" not in text


def test_post_undistinguish_control_absent_for_former_holder(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, user_id=7)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "distinguish-control" not in text
    # the mark stays
    assert '<span class="official-label official-moderator">Moderator</span>' in text


def test_post_distinguish_controls_absent_on_deleted(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    admin = _log_in_admin(client, auth)
    marked = _distinguished_post(make_post)
    marked.deleted_at = DELETED_AT
    own = make_post()
    own.user_id = admin.id
    own.deleted_at = DELETED_AT

    for post in (marked, own):
        post_service.post.return_value = post
        assert "distinguish-control" not in client.get(post.url_path).text


def _from(path: str) -> dict[str, str]:
    """Return the Referer header of a request sent from `path` on this site."""
    return {"referer": f"http://testserver{path}"}


LISTING_HTMX = {**HTMX, **_from(LISTING_BACK)}


def test_listing_approve_no_back(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    report_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.REPORTS)
    post = make_post()
    view = ReportView(
        slug="rep12345",
        created_at=DELETED_AT,
        reasons=["Spam"],
        text=None,
        reporter_name="a user",
        reporter_linked=False,
        outcome=None,
        closed_at=None,
        reply_slugs=[],
    )
    report_service.listing_reports.return_value = {post.id: ItemReports(open=[view], closed=[])}

    row = listing_row(client, post_service, post)

    assert '<span class="report-count-open">(1, 1 open)</span>' in row
    approve = row[row.index('<form id="item-approve-post-abc123"') :]
    # its route reads the listing out of Referer
    assert 'name="back"' not in approve[: approve.index("</form>")]


@pytest.mark.parametrize(
    ("origin", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        (
            "/user/SomeOne?type=post&after=1734567890123456",
            "/user/SomeOne?type=post&after=1734567890123456",
        ),
        ("/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", None),
        ("/~anime/abc123/some_title", None),
        ("/\\evil", None),
        ("/~anime?sort=junk", None),
    ],
)
def test_moderate_post_origin(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    origin: str,
    location: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post("/~anime/abc123/mod/remove", headers=_from(origin))

    assert response.status_code == 303
    assert response.headers["location"] == (location or post.url_path)


@pytest.mark.parametrize(
    ("origin", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        (
            "/user/SomeOne?type=post&after=1734567890123456",
            "/user/SomeOne?type=post&after=1734567890123456",
        ),
        ("/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", None),
        ("/~anime/abc123/some_title", None),
        ("/\\evil", None),
        ("/~anime?sort=junk", None),
    ],
)
def test_grant_edit_origin(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    origin: str,
    location: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post = make_post(title="New")
    post_service.edit_post_by_grant.return_value = post

    response = client.post("/~anime/abc123/mod-edit", data={"tags": "a"}, headers=_from(origin))

    assert response.status_code == 303
    assert response.headers["location"] == (location or post.url_path)


def test_moderate_post_htmx_user_page_item(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    text = listing_item(
        client.post(
            "/~anime/abc123/mod/remove",
            headers={**HTMX, **_from("/user/SomeOne?type=post&after=1734567890123456")},
        )
    )

    assert 'name="back"' not in form_part(text, "remove-form-post-abc123")


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_post_htmx_listing_removal(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    report_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    removed: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.user_id = 7
    post.removed_at = DELETED_AT if removed else None
    moderation_service.set_post_removed.return_value = post

    text = listing_item(client.post(f"/~anime/abc123/mod/{action}", headers=LISTING_HTMX))

    assert ('<span class="removed-label">Removed</span>' in text) is removed
    assert ("<summary>Restore</summary>" in text) is removed
    assert ("<summary>Remove</summary>" in text) is not removed
    # the next action reads the listing out of Referer again
    assert 'name="back"' not in form_part(
        text, f"{'restore' if removed else 'remove'}-form-post-abc123"
    )
    report_service.listing_reports.assert_awaited_once_with(holder, [post])
    mod_note_service.summaries.assert_awaited_once_with(holder, {7})


def test_moderate_post_htmx_listing_admin_delete(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post = _admin_deleted_post(make_post)
    moderation_service.admin_delete_post.return_value = post

    text = listing_item(client.post("/~anime/abc123/mod/delete", headers=LISTING_HTMX))

    assert '<span class="deleted-label">Deleted by an admin</span>' in text


def test_moderate_post_htmx_listing_lock(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post.locked_at = DELETED_AT
    moderation_service.set_post_locked.return_value = post

    text = listing_item(client.post("/~anime/abc123/mod/lock", headers=LISTING_HTMX))

    assert "<summary>Unlock comments</summary>" in text


def test_moderate_post_htmx_listing_distinguish(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = viewer.id
    post.distinguished_as = DistinguishedAs.MODERATOR
    moderation_service.set_post_distinguished.return_value = post

    text = listing_item(client.post("/~anime/abc123/mod/distinguish", headers=LISTING_HTMX))

    assert '<span class="official-label official-moderator">' in text
    assert "Undistinguish" in text
    # the author's delete, tags and undistinguish forms
    assert 'name="back"' not in text


def test_moderate_post_htmx_listing_without_referer(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH)
    post = make_post()
    post.distinguished_as = DistinguishedAs.MODERATOR
    moderation_service.set_post_distinguished.return_value = post
    # a stripped Referer: htmx's own page URL picks the listing item swap
    headers = {"hx-request": "true", "hx-current-url": "http://testserver/~anime?sort=new"}

    text = listing_item(client.post("/~anime/abc123/mod/distinguish", headers=headers))

    assert '<span class="official-label official-moderator">' in text


BOOKMARKS_BACK = "/bookmarks?type=post&after=1734567890123456"


def test_moderate_post_htmx_from_bookmarks(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.removed_at = DELETED_AT
    moderation_service.set_post_removed.return_value = post
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({post.id}))

    text = listing_item(
        client.post("/~anime/abc123/mod/remove", headers={**HTMX, **_from(BOOKMARKS_BACK)})
    )

    assert '<span class="removed-label">Removed</span>' in text
    assert ">Unbookmark</button>" in text
    bookmark_service.state.assert_awaited_once_with(holder, posts=[post])


def test_moderate_post_no_js_from_bookmarks(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    moderation_service.set_post_removed.return_value = make_post()

    response = client.post("/~anime/abc123/mod/remove", headers=_from(BOOKMARKS_BACK))

    assert response.status_code == 303
    assert response.headers["location"] == BOOKMARKS_BACK


def test_moderate_post_htmx_from_ignored(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.removed_at = DELETED_AT
    moderation_service.set_post_removed.return_value = post
    ignore_service.ignored.return_value = frozenset({post.id})

    text = listing_item(
        client.post(
            "/~anime/abc123/mod/remove",
            headers={**HTMX, **_from("/ignored?after=1734567890123456")},
        )
    )

    assert '<span class="removed-label">Removed</span>' in text
    assert ">Unignore</button>" in text
    ignore_service.ignored.assert_awaited_once_with(holder, [post])


def test_grant_edit_htmx_listing_title(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post(title="Fixed title")

    text = listing_item(
        client.post(GRANT_EDIT_URL, data={"title": "Fixed title"}, headers=LISTING_HTMX)
    )

    assert ">Fixed title</a>" in text


def test_grant_edit_htmx_listing_tags_gate(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.EDIT_TAGS)
    post = make_post(text="Who dies", tags=["spoiler.frieren"])
    post.excerpt = "Who dies"
    post_service.edit_post_by_grant.return_value = post

    text = listing_item(
        client.post(GRANT_EDIT_URL, data={"tags": "spoiler.frieren"}, headers=LISTING_HTMX)
    )

    assert '<li class="tag-spoiler">spoiler.frieren</li>' in text
    assert '<details class="post-preview concealed"' in text
    assert "Who dies" not in text


@pytest.mark.parametrize("action", ["distinguish", "undistinguish"])
def test_moderate_post_htmx_distinguish_swaps_article(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = viewer.id
    post.distinguished_as = DistinguishedAs.MODERATOR if action == "distinguish" else None
    moderation_service.set_post_distinguished.return_value = post
    mod_log_service.post_log.return_value = [_log_entry(actor=User(id=7, username="MyUser"))]

    response = client.post(f"/~anime/abc123/mod/{action}", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post')
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in response.text
    assert "<summary>Post log (1)</summary>" in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, viewer)


@pytest.mark.parametrize(
    ("action", "method"),
    [
        ("restore", "set_post_removed"),
        ("lock", "set_post_locked"),
        ("unlock", "set_post_locked"),
        ("delete", "admin_delete_post"),
    ],
)
@pytest.mark.parametrize(
    "headers", [{}, _from("/~anime/abc123"), {"referer": "http://evil.example/~anime"}]
)
def test_moderate_post_htmx_reloads(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    method: str,
    headers: dict[str, str],
) -> None:
    _log_in_admin(client, auth)
    post = make_post()
    getattr(moderation_service, method).return_value = post

    response = client.post(f"/~anime/abc123/mod/{action}", headers={**HTMX, **headers})

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


def test_grant_edit_invalid_htmx_listing(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed", "reason": ""}, {"tags": "Bad tags."}
    )

    response = client.post(GRANT_EDIT_URL, data={"tags": "typed"}, headers=LISTING_HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="grant-edit-form-post-abc123"')
    assert 'id="grant-tags-post-abc123"' in response.text
    # the swapped form stays on the listing, whose URL a resubmit sends as Referer
    assert 'name="back"' not in response.text


@pytest.mark.parametrize(
    ("headers", "back"),
    [({}, None), (_from("/mod/reports?after=abc123"), "/mod/reports?after=abc123")],
)
def test_grant_edit_invalid_no_js_back(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    headers: dict[str, str],
    back: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"title": "", "reason": ""}, {"title": "Bad title."}
    )

    response = client.post(GRANT_EDIT_URL, data={"title": ""}, headers=headers)

    assert response.status_code == 422
    form = form_part(response.text, "grant-edit-form-post")
    if back is None:
        assert 'name="back"' not in form
    else:
        assert f'<input type="hidden" name="back" value="{escape(back)}">' in form


def test_moderate_post_htmx_post_page_origin(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, Grant.POST_REMOVE, user_id=7)
    post = make_post()
    post.user_id = viewer.id
    post.distinguished_as = DistinguishedAs.MODERATOR
    moderation_service.set_post_distinguished.return_value = post
    moderation_service.set_post_removed.return_value = post
    headers = {**HTMX, **_from("/~anime/abc123/some_title")}

    # never the listing item: the post page swaps its article or reloads
    distinguished = client.post("/~anime/abc123/mod/distinguish", headers=headers)
    assert distinguished.status_code == 200
    assert distinguished.headers["hx-retarget"] == "#post"
    removed = client.post("/~anime/abc123/mod/remove", headers=headers)
    assert removed.status_code == 204
    assert removed.headers["hx-redirect"] == post.url_path


@pytest.mark.parametrize("action", ["remove", "restore", "lock", "unlock", "delete"])
@pytest.mark.parametrize("headers", [{}, _from(LISTING_BACK), _from("/~anime/abc123")])
def test_moderate_post_htmx_invalid_reason(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    action: str,
    headers: dict[str, str],
) -> None:
    _log_in_admin(client, auth)
    error = ValueError("Reasons can't contain line breaks or control characters.")
    for method in ("set_post_removed", "set_post_locked", "admin_delete_post"):
        getattr(moderation_service, method).side_effect = error

    response = client.post(
        f"/~anime/ABC123/mod/{action}", data={"reason": "a\tb"}, headers={**HTMX, **headers}
    )

    assert response.status_code == 422
    text = response.text
    path = f"/~anime/ABC123/mod/{action}"
    assert text.lstrip().startswith(
        f'<form id="{action}-form-post-abc123" method="post" action="{path}" {hx_form(path)}>'
    )
    assert (
        f'<input class="form-input" id="{action}-reason-post-abc123" name="reason" type="text"'
        f' maxlength="500" value="a\tb" aria-invalid="true"'
        f' aria-describedby="{action}-reason-error-post-abc123">'
    ) in text
    assert (
        f'<p class="form-error" id="{action}-reason-error-post-abc123">'
        "Reasons can&#39;t contain line breaks or control characters.</p>"
    ) in text
    assert 'name="back"' not in text
    assert "<html" not in text


def test_moderate_post_invalid_reason_no_js(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    moderation_service.set_post_removed.side_effect = ValueError("Bad reason.")

    response = client.post("/~anime/abc123/mod/remove", data={"reason": "a\tb"})

    # the error page, as before
    assert response.status_code == 422
    assert "<html" in response.text


# moderation: moving

MOVE_URL = "/~anime/abc123/mod/move"


def _moved_post(make_post: Callable[..., Post]) -> Post:
    post = make_post()
    post.group = Group(id=2, path="manga")
    return post


# the post page's URL before the move is an origin too: the redirect goes to the new one
@pytest.mark.parametrize("headers", [{}, _from("/~anime/abc123/ngnl_season_2_announced")])
@pytest.mark.parametrize("htmx", [False, True])
def test_move_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    headers: dict[str, str],
    htmx: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.return_value = _moved_post(make_post)

    response = client.post(
        MOVE_URL,
        data={"group": "manga", "reason": "x"},
        headers={**headers, **(HTMX if htmx else {})},
    )

    location = "/~manga/abc123/ngnl_season_2_announced"
    if htmx:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == location
    else:
        assert response.status_code == 303
        assert response.headers["location"] == location
    moderation_service.move_post.assert_awaited_once_with(
        actor=holder, slug="abc123", group_path="manga", reason="x", origin=MOD_ORIGIN
    )
    moderation_service.admin_delete_post.assert_not_awaited()


def test_move_post_htmx_listing(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.return_value = _moved_post(make_post)

    text = listing_item(
        client.post(MOVE_URL, data={"group": "manga"}, headers={**HTMX, **_from("/~anime")})
    )

    assert '<a href="/~manga">~manga</a>' in text
    # the next move is from the new group
    form = form_part(text, "move-form-post-abc123")
    assert 'action="/~manga/abc123/mod/move"' in form
    assert re.findall(r'<option value="([^"]+)"', form) == ["anime"]


def test_move_post_from_queue(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE, Grant.REPORTS)
    moderation_service.move_post.return_value = _moved_post(make_post)

    response = client.post(MOVE_URL, data={"group": "manga"}, headers=_from("/mod/reports"))

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"


@pytest.mark.parametrize(
    ("error", "status"),
    [(GroupNotFound(""), 404), (PostNotFound("abc123"), 404), (PostingRestricted("manga"), 403)],
)
def test_move_post_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    status: int,
) -> None:
    moderation_service.move_post.side_effect = error

    # a missing group reaches the service as ""
    assert client.post(MOVE_URL).status_code == status
    moderation_service.move_post.assert_awaited_once_with(
        actor=logged_in, slug="abc123", group_path="", reason="", origin=MOD_ORIGIN
    )


def test_move_post_logged_out(client: TestClient, moderation_service: MagicMock) -> None:
    response = client.post(MOVE_URL, data={"group": "manga"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    moderation_service.move_post.assert_not_awaited()


def test_move_post_htmx_invalid_reason(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.side_effect = ValueError("Bad reason.")
    reason = "a" * 501

    response = client.post(
        "/~Anime/ABC123/mod/move", data={"group": "manga", "reason": reason}, headers=HTMX
    )

    assert response.status_code == 422
    text = response.text
    path = "/~Anime/ABC123/mod/move"
    assert text.lstrip().startswith(
        f'<form id="move-form-post-abc123" method="post" action="{path}" {hx_form(path)}>'
    )
    assert '<option value="manga" selected>~manga</option>' in text
    assert "~anime" not in text
    assert (
        f'value="{reason}" aria-invalid="true" aria-describedby="move-reason-error-post-abc123">'
    ) in text
    assert '<p class="form-error" id="move-reason-error-post-abc123">Bad reason.</p>' in text
    assert "<html" not in text


def test_move_post_invalid_reason_no_js(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.side_effect = ValueError("Bad reason.")

    response = client.post(MOVE_URL, data={"group": "manga", "reason": "a\tb"})

    assert response.status_code == 422
    assert "<html" in response.text


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("listing", [False, True])
def test_mod_menu_move(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    own: bool,
    listing: bool,
) -> None:
    # the holder's only grant, so it alone brings the Mod menu
    _log_in_holder(client, auth, Grant.POST_MOVE)
    post = make_post()
    post.user_id = 9 if own else 7
    post_service.post.return_value = post

    if listing:
        row = listing_row(client, post_service, post)
        tools = row[row.index('<details class="post-mod-menu" name="actions-post-abc123">') :]
    else:
        tools = mod_tools(client.get(post.url_path).text)

    assert (
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Move</summary>' in tools
    )
    form = form_part(tools, "move-form-post-abc123")
    assert form.startswith(
        f'<form id="move-form-post-abc123" method="post" action="{MOVE_URL}" {hx_form(MOVE_URL)}>'
    )
    assert 'name="group" required>' in form
    # an empty first choice, then every target but the post's own group
    assert re.findall(r"<option.*</option>", form) == [
        '<option value=""></option>',
        '<option value="manga">~manga</option>',
    ]
    assert 'name="reason" type="text" maxlength="500"' in form
    assert '<button class="btn btn-primary" type="submit">Move</button>' in form


def test_mod_menu_move_after_lock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_admin(client, auth)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    positions = [
        tools.index(f"<summary>{word}</summary>")
        for word in ("Remove", "Lock comments", "Move", "Delete")
    ]
    assert positions == sorted(positions)


@pytest.mark.parametrize("grants", [None, (), (Grant.POST_LOCK,)])
def test_mod_menu_move_needs_grant(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...] | None,
) -> None:
    if grants is not None:
        _log_in_holder(client, auth, *grants)
    post = make_post()
    post_service.post.return_value = post

    assert "/mod/move" not in client.get(post.url_path).text
    assert "/mod/move" not in listing_row(client, post_service, post)


@pytest.mark.parametrize("deleted", [False, True])
def test_mod_menu_move_absent_on_hidden_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    deleted: bool,
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    post = make_post() if deleted else _removed_post(make_post)
    if deleted:
        post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert "/mod/move" not in client.get(post.url_path).text
    assert "/mod/move" not in listing_row(client, post_service, post)


def test_mod_menu_move_absent_on_deleted_post_for_admin(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    # an admin still sees the deleted post's content
    _log_in_admin(client, auth)
    post = _admin_deleted_post(make_post)
    post_service.post.return_value = post

    assert "/mod/move" not in client.get(post.url_path).text


AUTHOR = User(id=8, username="Commenter")
COMMENTS_URL = "/~anime/abc123/comments"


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
