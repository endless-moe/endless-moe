"""The comment's moderation route, `/mod/{action}`, and the controls that post to it."""

from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import CommentEdit, Post
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.votes import VoteState
from tests.unit.builders import (
    make_comment,
    make_log_entry,
    make_post,
    make_thread,
    make_user,
    make_viewer,
)
from tests.unit.routers.pages import (
    ENTRY_PAGES,
    HTMX,
    ORIGIN,
    comment_actions,
    comment_vote_form,
    comments_section,
    form_part,
    hx_form,
    page_part,
    referer,
)

DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
MOD_URL = "/~anime/abc123/comments/cmt123/mod"
SPAM_NOTE = ModNoteSummary(
    2, "spam_warning", "Spam warning", "links to spam", datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
)
MOD_MENU = '<details class="comment-mod-menu" name="actions-cmt123">'
NOTE_CONTROL = (
    '<details id="mod-note-control-comment-cmt123" class="mod-note-control" name="mod-cmt123">'
)
BAN_LINK = '<a class="ban-link" href="/mod/bans/SomeOne?post=abc123&amp;comment=cmt123">Ban</a>'
# text found in each control on SomeOne's comment
CONTROLS = [
    f"{MOD_URL}/remove",
    f"{MOD_URL}/restore",
    f"{MOD_URL}/lock",
    f"{MOD_URL}/unlock",
    f"{MOD_URL}/delete",
    "distinguish-control",
    NOTE_CONTROL,
    BAN_LINK,
]


def _distinguish_form(action: str, value: str | None, word: str) -> str:
    hidden = f'\n    <input type="hidden" name="as" value="{value}">' if value else ""
    path = f"{MOD_URL}/{action}"
    return (
        f'<form class="distinguish-control" method="post" action="{path}" {hx_form(path)}>'
        f'{hidden}\n    <button type="submit">{word}</button>\n  </form>'
    )


# the route


def test_moderate_comment_logged_out(
    client: TestClient, moderation_service: MagicMock, post: Post
) -> None:
    response = client.post(f"{MOD_URL}/remove")

    assert response.headers["location"] == "/login"
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_unknown_post(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    assert client.post(f"{MOD_URL}/remove").status_code == 404
    moderation_service.set_comment_removed.assert_not_awaited()


# only posts move
@pytest.mark.parametrize("action", ["explode", "move"])
def test_moderate_comment_unknown_action(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    action: str,
) -> None:
    log_in(make_viewer(Grant.ALL))

    response = client.post(f"{MOD_URL}/{action}", data={"group": "manga"})

    assert response.status_code == 404
    assert moderation_service.mock_calls == []


@pytest.mark.parametrize(
    ("action", "method", "error", "status_code"),
    [
        ("remove", "set_comment_removed", NotAllowed(), 403),
        ("remove", "set_comment_removed", ValueError("Bad reason."), 422),
        ("lock", "set_comment_locked", NotAllowed(), 403),
        ("lock", "set_comment_locked", ValueError("Bad reason."), 422),
        ("delete", "admin_delete_comment", NotAllowed(), 403),
        ("delete", "admin_delete_comment", CommentNotFound("cmt123"), 404),
        ("delete", "admin_delete_comment", ValueError("Bad reason."), 422),
        ("distinguish", "set_comment_distinguished", NotAllowed(), 403),
        ("distinguish", "set_comment_distinguished", CommentNotFound("cmt123"), 404),
    ],
)
def test_moderate_comment_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    method: str,
    error: Exception,
    status_code: int,
) -> None:
    getattr(moderation_service, method).side_effect = error

    response = client.post(f"{MOD_URL}/{action}", data={"reason": "a\tb"})

    assert response.status_code == status_code
    # the error page
    assert "<html" in response.text


@pytest.mark.parametrize(
    ("action", "method", "hint_id"),
    [
        ("remove", "set_comment_removed", ""),
        ("restore", "set_comment_removed", ""),
        ("lock", "set_comment_locked", "lock-reason-hint-cmt123 "),
        ("unlock", "set_comment_locked", ""),
        ("delete", "admin_delete_comment", ""),
    ],
)
def test_moderate_comment_htmx_invalid_reason(
    client: TestClient,
    admin: Viewer,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    method: str,
    hint_id: str,
) -> None:
    getattr(moderation_service, method).side_effect = ValueError(
        "Reasons can't contain line breaks or control characters."
    )
    path = f"/~anime/abc123/comments/CMT123/mod/{action}"

    response = client.post(path, data={"reason": "a\tb"}, headers=HTMX)

    assert response.status_code == 422
    text = response.text
    assert text.lstrip().startswith(
        f'<form id="{action}-form-cmt123" method="post" action="{path}" hx-post="{path}"'
    )
    assert (
        f'id="{action}-reason-cmt123" name="reason" type="text" maxlength="500" value="a\tb"'
        f' aria-invalid="true" aria-describedby="{hint_id}{action}-reason-error-cmt123">'
    ) in text
    assert (
        f'<p class="form-error" id="{action}-reason-error-cmt123">'
        "Reasons can&#39;t contain line breaks or control characters.</p>"
    ) in text
    assert "<html" not in text


@pytest.mark.parametrize(
    "origin", ["/mod/reports?after=abc123", "/mod/mail/cv2abc34", "/~anime?sort=new", *ENTRY_PAGES]
)
def test_moderate_comment_origin(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    origin: str,
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    moderation_service.set_comment_removed.return_value = make_comment()

    response = client.post(f"{MOD_URL}/remove", headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == origin


@pytest.mark.parametrize(
    "origin", ["/mod/reports?after=abc123", "/mod/mail/cv2abc34", "/~anime?sort=new"]
)
def test_moderate_comment_origin_htmx(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    origin: str,
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    moderation_service.set_comment_removed.return_value = make_comment()

    response = client.post(f"{MOD_URL}/remove", headers={**HTMX, **referer(origin)})

    # these pages have no comment to swap a fragment into
    assert response.status_code == 204
    assert response.headers["hx-redirect"] == origin
    assert "hx-retarget" not in response.headers


# request headers that lead back to the comment
DEFAULT_ORIGINS: list[dict[str, str]] = [
    referer("/~anime/abc123"),
    referer("/~anime/abc123/some_title"),
    {},
    {"referer": "http://evil.example/mod/reports"},
]


@pytest.mark.parametrize("headers", DEFAULT_ORIGINS)
def test_moderate_comment_origin_default(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    headers: dict[str, str],
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    moderation_service.set_comment_removed.return_value = make_comment(slug="cmt123")

    response = client.post(f"{MOD_URL}/remove", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"


@pytest.mark.parametrize("headers", DEFAULT_ORIGINS)
def test_moderate_comment_origin_default_htmx(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    headers: dict[str, str],
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    moderation_service.set_comment_removed.return_value = make_comment(slug="cmt123")

    response = client.post(f"{MOD_URL}/remove", headers={**HTMX, **headers})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"


# removing


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_comment(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    removed: bool,
) -> None:
    holder = log_in(make_viewer(Grant.COMMENT_REMOVE))
    moderation_service.set_comment_removed.return_value = make_comment(slug="cmt123")

    # the group in the URL isn't checked
    response = client.post(f"/~manga/abc123/comments/CMT123/mod/{action}", data={"reason": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"
    post_service.post.assert_awaited_once_with("abc123")
    moderation_service.set_comment_removed.assert_awaited_once_with(
        actor=holder, post=post, slug="CMT123", removed=removed, reason="x", origin=ORIGIN
    )


def test_moderate_comment_htmx_visible(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    holder = log_in(make_viewer(Grant.COMMENT_REMOVE))
    comment = make_comment(
        removed_at=DELETED_AT, removed_by=make_user(id=5, username="ModName"), removal_reason=None
    )
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{MOD_URL}/remove", headers=HTMX)

    comment_service.comment_html.assert_awaited_once_with(comment, holder)
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<details class="comment-itself" open>')
    assert '<p class="removed-label">Removed by ModName</p>' in response.text
    assert "<p>words</p>" in response.text
    assert "<summary>Restore</summary>" in response.text
    assert "post-log" not in response.text


@pytest.mark.parametrize(("post_tags", "gated"), [(["spoiler.frieren"], False), ([], True)])
def test_moderate_comment_htmx_reads_post_tags(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post_tags: list[str],
    gated: bool,
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    post_service.post.return_value = make_post(tags=post_tags)
    moderation_service.set_comment_removed.return_value = make_comment(tags=["spoiler.frieren"])
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{MOD_URL}/remove", headers=HTMX)

    assert response.status_code == 200
    assert ('<details class="concealed">' in response.text) is gated


@pytest.mark.parametrize(
    ("author_id", "headers", "gated"),
    [
        # the post's gate, which entry pages add unless the viewer wrote the post
        *((3, referer(page), True) for page in ENTRY_PAGES),
        *((7, referer(page), False) for page in ENTRY_PAGES),
        # the post page gates the post instead
        (3, {}, False),
    ],
)
def test_moderate_comment_htmx_entry_page_gate(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    author_id: int,
    headers: dict[str, str],
    gated: bool,
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    post_service.post.return_value = make_post(
        tags=["spoiler.frieren"], user=make_user(id=author_id)
    )
    moderation_service.set_comment_removed.return_value = make_comment()
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{MOD_URL}/remove", headers={**HTMX, **headers})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    assert ('<details class="concealed">' in response.text) is gated
    assert "<p>words</p>" in response.text


def test_moderate_comment_htmx_hidden(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # `comment_html` is None if the viewer can't see the comment
    moderation_service.set_comment_removed.return_value = make_comment(
        text="words",
        text_html="<p>words</p>",
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        removal_reason="off topic",
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{MOD_URL}/remove", headers=HTMX)

    assert '<div class="comment-text">[removed]</div>' in response.text
    assert "words" not in response.text
    assert "off topic" not in response.text


def test_moderate_comment_htmx_hidden_admin_deleted(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # an admin deleted the comment after it was removed, so the holder can't see it anymore
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    moderation_service.set_comment_removed.return_value = make_comment(
        text="words", text_html="<p>words</p>", deleted_at=DELETED_AT, admin_deleted=True
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{MOD_URL}/restore", headers=HTMX)

    assert '<p class="deleted-label">Deleted by an admin</p>' in response.text
    assert '<div class="comment-text">[deleted]</div>' in response.text
    assert "words" not in response.text
    assert "appeal-link" not in response.text


# locking


@pytest.mark.parametrize(("action", "locked"), [("lock", True), ("unlock", False)])
def test_moderate_comment_lock(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    action: str,
    locked: bool,
) -> None:
    holder = log_in(make_viewer(Grant.COMMENT_LOCK))
    moderation_service.set_comment_locked.return_value = make_comment(slug="cmt123")

    response = client.post(
        f"/~anime/abc123/comments/CMT123/mod/{action}", data={"reason": "heated"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"
    moderation_service.set_comment_locked.assert_awaited_once_with(
        actor=holder, post=post, slug="CMT123", locked=locked, reason="heated", origin=ORIGIN
    )
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_htmx_lock(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    comment_service: MagicMock,
    vote_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    holder = log_in(make_viewer(Grant.COMMENT_LOCK, Grant.USER_MOD_NOTES, Grant.USER_BAN))
    comment = make_comment(
        user=make_user(id=3, username="SomeOne"),
        locked_at=DELETED_AT,
        lock_reason="heated",
        vote_count=3,
    )
    moderation_service.set_comment_locked.return_value = comment
    vote_service.state.return_value = VoteState(
        open_comment_ids=frozenset({comment.id}), comment_ids=frozenset({comment.id})
    )
    comment_service.comment_html.return_value = "<p>words</p>"
    mod_note_service.summaries.return_value = {3: SPAM_NOTE}

    response = client.post(f"{MOD_URL}/lock", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    text = response.text
    assert '<span class="locked-label">Locked: heated</span>' in text
    assert "<p>words</p>" in text
    assert "<summary>Unlock</summary>" in text
    assert comment_vote_form("Voted (3)", voted=True) in text
    vote_service.state.assert_awaited_once_with(holder, comments=[comment])
    mod_note_service.summaries.assert_awaited_once_with(holder, {3})
    assert '<span id="mod-note-badge-comment-cmt123" class="mod-note-badge-slot">' in text
    assert 'class="mod-note-badge mod-note-spam_warning"' in text
    assert NOTE_CONTROL in text
    assert BAN_LINK in text


def test_moderate_comment_htmx_lock_hidden(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # the lock grant alone doesn't show the holder a removed comment
    log_in(make_viewer(Grant.COMMENT_LOCK))
    moderation_service.set_comment_locked.return_value = make_comment(
        text="words",
        text_html="<p>words</p>",
        removed_at=DELETED_AT,
        locked_at=DELETED_AT,
        lock_reason="heated",
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{MOD_URL}/lock", headers=HTMX)

    assert '<div class="comment-text">[removed]</div>' in response.text
    assert "words" not in response.text
    assert "Locked: heated" in response.text
    assert f'action="{MOD_URL}/unlock"' in response.text


# admin deletion


def test_moderate_comment_delete(
    client: TestClient, admin: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.admin_delete_comment.return_value = make_comment(slug="cmt123")

    response = client.post("/~anime/abc123/comments/CMT123/mod/delete", data={"reason": "illegal"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"
    moderation_service.admin_delete_comment.assert_awaited_once_with(
        actor=admin, post=post, slug="CMT123", reason="illegal", origin=ORIGIN
    )
    moderation_service.set_comment_removed.assert_not_awaited()
    moderation_service.set_comment_locked.assert_not_awaited()


def test_moderate_comment_delete_htmx(
    client: TestClient,
    admin: Viewer,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    moderation_service.admin_delete_comment.return_value = make_comment(
        deleted_at=DELETED_AT, admin_deleted=True
    )
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{MOD_URL}/delete", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    # admins still see deleted comments
    assert '<p class="deleted-label">Deleted by an admin · purges' in response.text
    assert "<p>words</p>" in response.text
    assert "mod/delete" not in response.text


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
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    data: dict[str, str],
    distinguished_as: DistinguishedAs | None,
) -> None:
    holder = log_in(make_viewer(Grant.DISTINGUISH))
    moderation_service.set_comment_distinguished.return_value = make_comment(slug="cmt123")

    response = client.post(f"/~manga/abc123/comments/CMT123/mod/{action}", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"
    post_service.post.assert_awaited_once_with("abc123")
    moderation_service.set_comment_distinguished.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="CMT123",
        distinguished_as=distinguished_as,
        origin=ORIGIN,
    )
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_distinguish_bad_value(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))

    response = client.post(f"{MOD_URL}/distinguish", data={"as": "Admin"})

    assert response.status_code == 422
    moderation_service.set_comment_distinguished.assert_not_awaited()


def test_moderate_comment_distinguish_htmx(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    post: Post,
) -> None:
    holder = log_in(make_viewer(Grant.DISTINGUISH))
    comment = make_comment(
        user=make_user(id=7, username="MyUser"), distinguished_as=DistinguishedAs.MODERATOR
    )
    moderation_service.set_comment_distinguished.return_value = comment
    mod_log_service.post_log.return_value = [
        make_log_entry(
            action="comment_distinguished",
            description="marked a comment as official (Moderator)",
            comment=comment,
        )
    ]

    response = client.post(f"{MOD_URL}/distinguish", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    text = response.text
    assert text.lstrip().startswith(
        '<details class="comment-itself official official-moderator" open>'
    )
    assert '<span class="official-label official-moderator">Moderator</span>' in text
    assert "mod/undistinguish" in text
    log = text[text.index('<section id="post-log" class="post-log" hx-swap-oob="true">') :]
    assert '<a href="#comment-cmt123">a comment</a>' in log
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_moderate_comment_distinguish_htmx_from_entry_page(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    post: Post,
    page: str,
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))
    moderation_service.set_comment_distinguished.return_value = make_comment(
        user=make_user(id=7, username="MyUser"), distinguished_as=DistinguishedAs.MODERATOR
    )

    response = client.post(f"{MOD_URL}/distinguish", headers={**HTMX, **referer(page)})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    assert "mod/undistinguish" in response.text
    # entry pages have no post log
    assert "post-log" not in response.text
    mod_log_service.post_log.assert_not_awaited()


# the Mod menu


@pytest.mark.parametrize("grants", [(), (Grant.POST_REMOVE, Grant.POST_LOCK)])
def test_comment_mod_menu_absent(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    log_in(make_viewer(*grants))
    comment_service.thread.return_value = make_thread(make_comment(user=make_user(id=3)))
    mod_note_service.summaries.return_value = {3: SPAM_NOTE}

    text = client.get(post.url_path).text

    section = comments_section(text)
    assert "comment-mod-menu" not in section
    assert "mod-control" not in section
    assert "mod/lock" not in section
    assert "mod-note-badge" not in text
    assert "/mod/notes" not in text
    assert "Add mod note" not in text
    assert "/mod/bans" not in text


@pytest.mark.parametrize(
    ("grant", "control"),
    [
        (Grant.COMMENT_REMOVE, f"{MOD_URL}/remove"),
        (Grant.COMMENT_LOCK, f"{MOD_URL}/lock"),
        (Grant.USER_MOD_NOTES, NOTE_CONTROL),
        (Grant.USER_BAN, BAN_LINK),
    ],
)
def test_comment_mod_menu_control_per_grant(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
    grant: Grant,
    control: str,
) -> None:
    log_in(make_viewer(grant))
    comment_service.thread.return_value = make_thread(
        make_comment(user=make_user(username="SomeOne"))
    )

    section = comments_section(client.get(post.url_path).text)

    assert [c for c in CONTROLS if c in section] == [control]


def test_comment_mod_menu_all_controls(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    log_in(
        make_viewer(Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK, Grant.USER_BAN, Grant.USER_MOD_NOTES)
    )
    comment_service.thread.return_value = make_thread(
        make_comment(user=make_user(id=3, username="SomeOne"))
    )
    mod_note_service.summaries.return_value = {3: SPAM_NOTE}

    article = comment_actions(client.get(post.url_path).text, "cmt123")

    header = page_part(article, '<summary class="comment-header">', "<time")
    assert '<span id="mod-note-badge-comment-cmt123" class="mod-note-badge-slot">' in header
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/SomeOne"' in header
    assert '<span class="mod-note-badge-more">+1</span>' in header

    before, menu = article.split(MOD_MENU)
    assert 'class="comment-reply"' in before
    assert 'class="report-control"' in before
    assert [c for c in CONTROLS if c in before] == []
    assert "<summary>Mod</summary>" in menu
    order = [
        '<details class="mod-control" name="mod-cmt123">\n  <summary>Remove</summary>',
        '<details class="mod-control" name="mod-cmt123">\n  <summary>Lock</summary>',
        NOTE_CONTROL,
        BAN_LINK,
    ]
    positions = [menu.index(item) for item in order]
    assert positions == sorted(positions)

    remove = form_part(menu, "remove-form-cmt123")
    assert f'action="{MOD_URL}/remove" hx-post="{MOD_URL}/remove"' in remove
    assert 'maxlength="500" value="">' in remove
    assert "reason-hint" not in remove

    lock = form_part(menu, "lock-form-cmt123")
    assert f'action="{MOD_URL}/lock" hx-post="{MOD_URL}/lock"' in lock
    assert 'maxlength="500" value="" aria-describedby="lock-reason-hint-cmt123">' in lock
    assert (
        '<p class="form-hint" id="lock-reason-hint-cmt123">Shown to everyone on the comment.</p>'
        in lock
    )

    note = page_part(menu, NOTE_CONTROL, "</details>")
    assert 'hx-post="/mod/notes/SomeOne"' in note
    assert 'hx-target="closest details"' in note
    assert '<input type="hidden" name="post" value="abc123">' in note
    assert '<input type="hidden" name="comment" value="cmt123">' in note


def test_comment_mod_note_empty_slot(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
) -> None:
    log_in(make_viewer(Grant.USER_MOD_NOTES))
    comment_service.thread.return_value = make_thread(make_comment())

    text = client.get(post.url_path).text

    assert '<span id="mod-note-badge-comment-cmt123" class="mod-note-badge-slot"></span>' in text


def test_comment_mod_menu_admin(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    edit = CommentEdit(
        comment_id=5, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    comment_service.thread.return_value = make_thread(
        make_comment(id=5, user=make_user(id=3)), edits={5: [edit]}
    )

    article = comment_actions(client.get(post.url_path).text, "cmt123")

    before, menu = article.split(MOD_MENU)
    assert "edit-versions" not in before
    assert '<details class="edit-versions" name="mod-cmt123">' in menu
    assert '<details class="delete-control admin-delete" name="mod-cmt123">' in menu
    assert "<p>This can't be undone.</p>" in menu
    delete = form_part(menu, "delete-form-cmt123")
    assert f'action="{MOD_URL}/delete" hx-post="{MOD_URL}/delete"' in delete
    assert 'id="delete-reason-cmt123" name="reason" type="text" maxlength="500"' in delete
    assert '<button class="btn btn-danger" type="submit">Delete this comment</button>' in delete


def test_comment_mod_menu_delete_absent_for_all_grant(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
) -> None:
    log_in(make_viewer(Grant.ALL))
    comment_service.thread.return_value = make_thread(make_comment())

    section = comments_section(client.get(post.url_path).text)

    assert f"{MOD_URL}/remove" in section
    assert "mod/delete" not in section


def test_comment_mod_menu_removed_and_locked(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(
            removed_at=DELETED_AT,
            removed_by=make_user(id=5, username="ModName"),
            locked_at=DELETED_AT,
        )
    )

    section = comments_section(client.get(post.url_path).text)

    assert "<summary>Restore</summary>" in section
    assert f'action="{MOD_URL}/restore"' in section
    assert "<summary>Unlock</summary>" in section
    assert f'action="{MOD_URL}/unlock"' in section
    assert f'action="{MOD_URL}/delete"' in section
    # no hint because unlock reasons are only shown in the moderation log
    assert "reason-hint" not in section


def test_comment_mod_menu_hidden_removed(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    # without the remove grant the comment is hidden but can still be locked
    log_in(make_viewer(Grant.COMMENT_LOCK, Grant.USER_MOD_NOTES, Grant.USER_BAN))
    comment_service.thread.return_value = make_thread(
        make_comment(id=5, user=make_user(id=3), removed_at=DELETED_AT), hidden={5}
    )
    mod_note_service.summaries.return_value = {3: SPAM_NOTE}

    section = comments_section(client.get(post.url_path).text)

    assert '<span class="comment-author">[removed]</span>' in section
    assert '<div class="comment-text">[removed]</div>' in section
    assert MOD_MENU in section
    assert "<summary>Lock</summary>" in section
    assert f'action="{MOD_URL}/lock"' in section
    assert "mod/restore" not in section
    assert "mod-note-badge" not in section
    assert "Add mod note" not in section
    assert "/mod/bans" not in section


@pytest.mark.parametrize("grant", [Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK])
def test_comment_mod_menu_deleted(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
    grant: Grant,
) -> None:
    log_in(make_viewer(grant))
    comment_service.thread.return_value = make_thread(
        make_comment(id=5, deleted_at=DELETED_AT), hidden={5}
    )

    assert "mod-control" not in comments_section(client.get(post.url_path).text)


def test_comment_mod_menu_deleted_admin(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    # someone else's distinguished comment, then the admin's own
    comment_service.thread.return_value = make_thread(
        make_comment(distinguished_as=DistinguishedAs.MODERATOR, deleted_at=DELETED_AT),
        make_comment(
            id=6,
            slug="own456",
            user=make_user(id=7, username="MyUser"),
            deleted_at=DELETED_AT,
        ),
    )

    section = comments_section(client.get(post.url_path).text)

    assert section.count("Deleted · purges") == 2
    assert '<span class="official-label official-moderator">Moderator</span>' in section
    assert "mod/delete" not in section
    assert "distinguish-control" not in section
    assert NOTE_CONTROL in section
    assert '<input type="hidden" name="comment" value="cmt123">' in section


def test_comment_mod_menu_deleted_author(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    log_in(make_viewer(Grant.USER_MOD_NOTES, Grant.USER_BAN))
    comment_service.thread.return_value = make_thread(
        make_comment(user=make_user(id=8, username=None, deleted_at=DELETED_AT))
    )
    mod_note_service.summaries.return_value = {8: SPAM_NOTE}

    section = comments_section(client.get(post.url_path).text)

    assert "comment-mod-menu" not in section
    assert "mod-note-badge" not in section
    assert "Add mod note" not in section
    assert "/mod/bans" not in section


def test_comment_own_holder(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))
    comment_service.thread.return_value = make_thread(
        make_comment(user=make_user(id=7, username="MyUser"))
    )

    article = comment_actions(client.get(post.url_path).text, "cmt123")

    before, menu = article.split(MOD_MENU)
    assert "distinguish-control" not in before
    assert _distinguish_form("distinguish", "moderator", "Distinguish") in menu
    assert "as admin" not in article
    assert "undistinguish" not in article


def test_comment_own_admin(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(user=make_user(id=7, username="MyUser"))
    )

    section = comments_section(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish as moderator") in section
    assert _distinguish_form("distinguish", "admin", "Distinguish as admin") in section
    assert "mod/delete" not in section
    # the author's delete
    assert 'action="/~anime/abc123/comments/cmt123/delete"' in section


@pytest.mark.parametrize(("grants", "author_id"), [((Grant.DISTINGUISH,), 3), ((), 7)])
def test_comment_distinguish_control_absent(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
    author_id: int,
) -> None:
    # a holder on someone else's comment, then an author without the grant
    log_in(make_viewer(*grants))
    comment_service.thread.return_value = make_thread(make_comment(user=make_user(id=author_id)))

    assert "distinguish" not in comments_section(client.get(post.url_path).text)


@pytest.mark.parametrize(
    ("viewer", "author_id"),
    [(make_viewer(Grant.DISTINGUISH), 7), (make_viewer(is_admin=True), 3)],
)
def test_comment_undistinguish_control(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
    viewer: Viewer,
    author_id: int,
) -> None:
    # the author, then an admin on someone else's comment
    log_in(viewer)
    comment_service.thread.return_value = make_thread(
        make_comment(user=make_user(id=author_id), distinguished_as=DistinguishedAs.MODERATOR)
    )

    section = comments_section(client.get(post.url_path).text)

    assert _distinguish_form("undistinguish", None, "Undistinguish") in section
    assert "mod/distinguish" not in section


def test_comment_undistinguish_control_absent_for_former_holder(
    client: TestClient, logged_in: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(
            user=make_user(id=7, username="MyUser"), distinguished_as=DistinguishedAs.MODERATOR
        )
    )

    section = comments_section(client.get(post.url_path).text)

    assert "distinguish-control" not in section
    # the mark stays
    assert '<span class="official-label official-moderator">Moderator</span>' in section
