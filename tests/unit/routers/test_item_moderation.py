"""The post's moderation routes, `/mod-edit` and `/mod/{action}`, and the controls for them."""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape
from unittest.mock import MagicMock, call

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Group, Post, PostEdit
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.comments import Thread
from endless_moe.services.posts import PostEditInvalid, PostingRestricted
from endless_moe.services.reports import ItemReports, ReportView
from endless_moe.services.votes import VoteState
from tests.unit.builders import make_log_entry, make_post, make_user, make_viewer
from tests.unit.routers.pages import (
    BOOKMARKS_BACK,
    HTMX,
    LISTING_BACK,
    LISTING_HTMX,
    ORIGIN,
    VOTES_BACK,
    form_part,
    hx_form,
    listing_item,
    listing_row,
    mod_tools,
    page_part,
    post_actions,
    post_vote_form,
    referer,
)

DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
GRANT_EDIT_URL = "/~anime/abc123/mod-edit"
MOVE_URL = "/~anime/abc123/mod/move"
USER_PAGE_BACK = "/user/SomeOne?type=post&after=1734567890123456"
POST_NOTE_CONTROL = (
    '<details id="mod-note-control-post-abc123" class="mod-note-control" name="mod-post-abc123">'
)
BAN_LINK = '<a class="ban-link" href="/mod/bans/B?post=abc123">Ban</a>'
# text found in each control on B's post
CONTROLS = [
    "/~anime/abc123/mod-edit",
    "/~anime/abc123/mod/remove",
    "/~anime/abc123/mod/restore",
    "/~anime/abc123/mod/lock",
    "/~anime/abc123/mod/move",
    "/~anime/abc123/mod/delete",
    "distinguish-control",
    POST_NOTE_CONTROL,
    BAN_LINK,
]


def _grant_section(text: str) -> str:
    return page_part(text, '<details class="grant-edit-control"', "</details>")


def _distinguish_form(action: str, value: str | None, word: str) -> str:
    hidden = f'\n  <input type="hidden" name="as" value="{value}">' if value else ""
    path = f"/~anime/abc123/mod/{action}"
    return (
        f'<form class="distinguish-control" method="post" action="{path}" {hx_form(path)}>'
        f'{hidden}\n  <button type="submit">{word}</button>\n</form>'
    )


@pytest.mark.parametrize("url", [GRANT_EDIT_URL, "/~anime/abc123/mod/remove", MOVE_URL])
def test_mod_routes_logged_out(
    client: TestClient, post_service: MagicMock, moderation_service: MagicMock, url: str
) -> None:
    response = client.post(url, data={"title": "x", "group": "manga"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.edit_post_by_grant.assert_not_awaited()
    moderation_service.set_post_removed.assert_not_awaited()
    moderation_service.move_post.assert_not_awaited()


# editing tags and title by grant


def test_grant_edit(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.return_value = make_post(title="New")

    # the group in the URL isn't checked
    response = client.post(
        "/~manga/ABC123/mod-edit", data={"title": "New", "tags": "a\nb", "reason": "why"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123/new"
    post_service.edit_post_by_grant.assert_awaited_once_with(
        actor=holder, slug="ABC123", title="New", tags="a\nb", reason="why", origin=ORIGIN
    )


def test_grant_edit_absent_fields_are_none(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.return_value = make_post()

    client.post(GRANT_EDIT_URL)

    post_service.edit_post_by_grant.assert_awaited_once_with(
        actor=holder, slug="abc123", title=None, tags=None, reason="", origin=ORIGIN
    )


@pytest.mark.parametrize(
    "origin",
    [
        "/~anime?sort=new",
        USER_PAGE_BACK,
        "/mod/reports?after=abc123",
        "/mod/mail/cv2abc34",
    ],
)
def test_grant_edit_origin(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock, origin: str
) -> None:
    log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.return_value = make_post()

    response = client.post(GRANT_EDIT_URL, data={"tags": "a"}, headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == origin


@pytest.mark.parametrize(
    "origin", ["/~anime/abc123", "/~anime/abc123/some_title", "/\\evil", "/~anime?sort=junk"]
)
def test_grant_edit_origin_ignored(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock, origin: str
) -> None:
    log_in(make_viewer(Grant.ALL))
    post = make_post(title="New")
    post_service.edit_post_by_grant.return_value = post

    response = client.post(GRANT_EDIT_URL, data={"tags": "a"}, headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_grant_edit_htmx_tags_only_swaps_article(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_log_service: MagicMock,
    vote_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.EDIT_TAGS))
    post = make_post(id=1, tags=["frieren"], vote_count=3)
    vote_service.state.return_value = VoteState(
        open_post_ids=frozenset({1}), post_ids=frozenset({1})
    )
    post_service.edit_post_by_grant.return_value = post

    response = client.post(GRANT_EDIT_URL, data={"tags": "frieren"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post">')
    assert '<li><a href="/~anime?tag=frieren">frieren</a></li>' in response.text
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in response.text
    assert post_vote_form(3, voted=True) in response.text
    vote_service.state.assert_awaited_once_with(holder, posts=[post])
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


def test_grant_edit_htmx_with_title_redirects(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.return_value = make_post(title="NGNL season 2 announced")

    response = client.post(GRANT_EDIT_URL, data={"title": "New", "tags": "a"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~anime/abc123/ngnl_season_2_announced"


def test_grant_edit_htmx_listing_title(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.return_value = make_post(title="Fixed title")

    text = listing_item(
        client.post(GRANT_EDIT_URL, data={"title": "Fixed title"}, headers=LISTING_HTMX)
    )

    assert ">Fixed title</a>" in text


def test_grant_edit_htmx_listing_tags_gate(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.EDIT_TAGS))
    post_service.edit_post_by_grant.return_value = make_post(
        text="Who dies", excerpt="Who dies", tags=["spoiler.frieren"]
    )

    text = listing_item(
        client.post(GRANT_EDIT_URL, data={"tags": "spoiler.frieren"}, headers=LISTING_HTMX)
    )

    assert (
        '<li class="tag-spoiler"><a href="/~anime?sort=new&amp;period=7d&amp;tag=spoiler.frieren">'
        "spoiler.frieren</a></li>"
    ) in text
    assert '<details class="post-preview concealed"' in text
    assert "Who dies" not in text


@pytest.mark.parametrize(
    ("headers", "form_id", "tags_id"),
    [
        ({}, "grant-edit-form-post", "grant-tags-post"),
        # listings have a form per post, so the ids include the slug
        (referer(LISTING_BACK), "grant-edit-form-post-abc123", "grant-tags-post-abc123"),
    ],
)
def test_grant_edit_invalid_htmx(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    headers: dict[str, str],
    form_id: str,
    tags_id: str,
) -> None:
    log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(tags=["old"]),
        {"tags": "typed", "reason": "my reason"},
        {"tags": "Bad tags."},
    )

    response = client.post(GRANT_EDIT_URL, data={"tags": "typed"}, headers={**HTMX, **headers})

    assert response.status_code == 422
    assert response.text.lstrip().startswith(f'<form id="{form_id}"')
    assert f'id="{tags_id}"' in response.text
    assert '<tag-input data-kind="grant" data-saved="old">' in response.text
    assert 'hx-post="/~anime/abc123/mod-edit"' in response.text
    assert ">typed</textarea>" in response.text
    assert "Bad tags." in response.text
    assert 'value="my reason"' in response.text
    # only the submitted fields
    assert 'name="title"' not in response.text
    assert 'name="back"' not in response.text
    assert "<html" not in response.text


def test_grant_edit_invalid_no_js(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.ALL))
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
    assert 'name="back"' not in form_part(response.text, "grant-edit-form-post")


def test_grant_edit_invalid_no_js_keeps_origin(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.ALL))
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"title": "", "reason": ""}, {"title": "Bad title."}
    )
    back = "/mod/reports?after=abc123"

    response = client.post(GRANT_EDIT_URL, data={"title": ""}, headers=referer(back))

    assert response.status_code == 422
    form = form_part(response.text, "grant-edit-form-post")
    assert f'<input type="hidden" name="back" value="{escape(back)}">' in form


@pytest.mark.parametrize(
    ("error", "status_code"), [(PostNotFound("abc123"), 404), (NotAllowed(), 403)]
)
def test_grant_edit_refused(
    client: TestClient,
    logged_in: Viewer,
    post_service: MagicMock,
    error: Exception,
    status_code: int,
) -> None:
    post_service.edit_post_by_grant.side_effect = error

    assert client.post(GRANT_EDIT_URL, data={"title": "x"}).status_code == status_code


@pytest.mark.parametrize(
    ("grant", "title", "tags"),
    [(Grant.ALL, True, True), (Grant.EDIT_TAGS, False, True), (Grant.EDIT_TITLE, True, False)],
)
def test_grant_edit_control_fields(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    grant: Grant,
    title: bool,
    tags: bool,
) -> None:
    log_in(make_viewer(grant))
    post = make_post(title="NGNL season 2 announced", tags=["a", "b"], pinned_tags=["a"])
    post_service.post.return_value = post

    section = _grant_section(client.get(post.url_path).text)

    assert section.startswith('<details class="grant-edit-control" name="actions-post">')
    assert "<summary>Change tags or title</summary>" in section
    assert 'action="/~anime/abc123/mod-edit"' in section
    assert ('name="title"' in section) is title
    assert ('value="NGNL season 2 announced"' in section) is title
    assert ('name="tags"' in section) is tags
    assert (">a\nb</textarea>" in section) is tags
    # holders can remove pinned tags, so those aren't marked
    assert ('<tag-input data-kind="grant" data-saved="a\nb">' in section) is tags
    assert 'name="reason"' in section
    assert "Shown in the moderation log, not the post log." in section


@pytest.mark.parametrize("grant", list(Grant))
def test_grant_edit_control_absent_on_own_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    grant: Grant,
) -> None:
    # on their own post a holder uses the author's form
    log_in(make_viewer(grant))
    post = make_post(user=make_user(id=7, username="MyUser"))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "grant-edit-control" not in text
    assert 'class="edit-control"' in text


# the Mod menu


def test_mod_menu_absent_logged_out(
    client: TestClient, post_service: MagicMock, post: Post
) -> None:
    text = client.get(post.url_path).text

    assert 'class="post-mod-menu"' not in text
    assert "grant-edit-control" not in text
    assert "/mod-edit" not in text
    assert "/mod/move" not in text
    assert "/mod/move" not in listing_row(client, post_service, post)


@pytest.mark.parametrize("grants", [(), (Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK)])
def test_mod_menu_absent(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    log_in(make_viewer(*grants))

    text = client.get(post.url_path).text

    assert '<details class="report-control" name="actions-post">' in post_actions(text)
    assert "post-mod-menu" not in text
    assert "<summary>Mod</summary>" not in text
    assert "grant-edit-control" not in text
    assert "/mod-edit" not in text
    assert "/mod/bans" not in text
    assert "/mod/move" not in text
    assert "/mod/move" not in listing_row(client, post_service, post)


@pytest.mark.parametrize(
    ("grant", "control"),
    [
        (Grant.POST_REMOVE, "/~anime/abc123/mod/remove"),
        (Grant.POST_LOCK, "/~anime/abc123/mod/lock"),
        (Grant.POST_MOVE, "/~anime/abc123/mod/move"),
        (Grant.USER_MOD_NOTES, POST_NOTE_CONTROL),
        (Grant.USER_BAN, BAN_LINK),
    ],
)
def test_mod_menu_control_per_grant(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    grant: Grant,
    control: str,
) -> None:
    log_in(make_viewer(grant))
    post = make_post(user=make_user(id=8, username="B"))
    post_service.post.return_value = post

    actions = post_actions(client.get(post.url_path).text)
    row = listing_row(client, post_service, post)

    assert [c for c in CONTROLS if c in actions] == [control]
    assert [c for c in CONTROLS if c in row] == [control]


def test_mod_menu_all_controls(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    holder = log_in(
        make_viewer(Grant.POST_REMOVE, Grant.POST_LOCK, Grant.USER_BAN, Grant.USER_MOD_NOTES)
    )
    post = make_post(user=make_user(id=8, username="B"))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    actions = post_actions(text)
    assert actions.index('<details class="report-control"') < actions.index(
        '<details class="post-mod-menu" name="actions-post">'
    )
    tools = mod_tools(text)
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

    remove_path = "/~anime/abc123/mod/remove"
    remove = form_part(tools, "remove-form-post-abc123")
    assert remove.startswith(
        f'<form id="remove-form-post-abc123" method="post" action="{remove_path}"'
        f" {hx_form(remove_path)}>"
    )
    assert 'id="remove-reason-post-abc123" name="reason" type="text" maxlength="500"' in remove
    assert '<button class="btn btn-primary" type="submit">Remove</button>' in remove

    lock_path = "/~anime/abc123/mod/lock"
    lock = form_part(tools, "lock-form-post-abc123")
    assert lock.startswith(
        f'<form id="lock-form-post-abc123" method="post" action="{lock_path}" {hx_form(lock_path)}>'
    )
    assert 'id="lock-reason-post-abc123" name="reason" type="text" maxlength="500"' in lock
    assert '<button class="btn btn-primary" type="submit">Lock comments</button>' in lock

    mod_note_service.summaries.assert_awaited_once_with(holder, {8})
    assert '<span id="mod-note-badge-post-abc123" class="mod-note-badge-slot"></span>' in text
    assert 'hx-post="/mod/notes/B"' in tools
    assert 'hx-target="closest details"' in tools
    assert '<input type="hidden" name="post" value="abc123">' in tools
    assert 'name="comment"' not in tools


def test_mod_menu_admin(
    client: TestClient, admin: Viewer, post_service: MagicMock, comment_service: MagicMock
) -> None:
    post = make_post(user=make_user(id=8, username="B"), distinguished_as=DistinguishedAs.MODERATOR)
    post_service.post.return_value = post
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    text = client.get(post.url_path).text

    tools = mod_tools(text)
    order = [
        _distinguish_form("undistinguish", None, "Undistinguish"),
        '<details class="edit-versions" name="mod-post-abc123">',
        "<summary>Remove</summary>",
        "<summary>Lock comments</summary>",
        "<summary>Move</summary>",
        '<details class="delete-control admin-delete" name="mod-post-abc123">\n'
        "  <summary>Delete</summary>",
    ]
    positions = [tools.index(item) for item in order]
    assert positions == sorted(positions)
    assert "mod/distinguish" not in text
    assert "<p>This can't be undone.</p>" in tools
    path = "/~anime/abc123/mod/delete"
    form = f'<form id="delete-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {hx_form(path)}>" in tools
    assert 'id="delete-reason-post-abc123" name="reason" type="text" maxlength="500"' in tools
    assert '<button class="btn btn-danger" type="submit">Delete this post</button>' in tools


def test_mod_menu_delete_absent_for_all_grant(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post: Post
) -> None:
    log_in(make_viewer(Grant.ALL))

    tools = mod_tools(client.get(post.url_path).text)

    assert "mod/remove" in tools
    assert "mod/delete" not in tools


def test_mod_menu_own_post_holder(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))
    post = make_post(user=make_user(id=7, username="MyUser"))
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish") in tools
    assert "as admin" not in tools
    assert "undistinguish" not in tools


def test_mod_menu_own_post_admin(
    client: TestClient, admin: Viewer, post_service: MagicMock
) -> None:
    post = make_post(user=make_user(id=7, username="MyUser"))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    tools = mod_tools(text)
    assert _distinguish_form("distinguish", "moderator", "Distinguish as moderator") in tools
    assert _distinguish_form("distinguish", "admin", "Distinguish as admin") in tools
    assert "mod/delete" not in text
    # the author's delete
    assert 'action="/~anime/abc123/delete"' in text


@pytest.mark.parametrize(("grants", "author_id"), [((Grant.DISTINGUISH,), 3), ((), 7)])
def test_mod_menu_distinguish_absent(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    grants: tuple[Grant, ...],
    author_id: int,
) -> None:
    # a holder on someone else's post, then an author without the grant
    log_in(make_viewer(*grants))
    post = make_post(user=make_user(id=author_id))
    post_service.post.return_value = post

    assert "distinguish" not in client.get(post.url_path).text


def test_mod_menu_own_distinguished_post(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))
    post = make_post(
        user=make_user(id=7, username="MyUser"), distinguished_as=DistinguishedAs.MODERATOR
    )
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert _distinguish_form("undistinguish", None, "Undistinguish") in mod_tools(text)
    assert "mod/distinguish" not in text


def test_undistinguish_absent_for_former_holder(
    client: TestClient, logged_in: Viewer, post_service: MagicMock
) -> None:
    post = make_post(
        user=make_user(id=7, username="MyUser"), distinguished_as=DistinguishedAs.MODERATOR
    )
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "distinguish-control" not in text
    # the mark stays
    assert '<span class="official-label official-moderator">Moderator</span>' in text


def test_mod_menu_locked_post(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.POST_LOCK))
    post = make_post(locked_at=DELETED_AT)
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert "<summary>Unlock comments</summary>" in tools
    assert 'action="/~anime/abc123/mod/unlock"' in tools


def test_mod_menu_note_control_on_visible_removed_post(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.USER_MOD_NOTES, Grant.POST_REMOVE))
    post = make_post(removed_at=DELETED_AT, removed_by=make_user(id=5, username="ModName"))
    post_service.post.return_value = post

    tools = mod_tools(client.get(post.url_path).text)

    assert POST_NOTE_CONTROL in tools
    assert '<input type="hidden" name="post" value="abc123">' in tools


@pytest.mark.parametrize(
    ("grant", "control", "word"),
    [
        (Grant.POST_REMOVE, "/~anime/abc123/mod/restore", "Restore"),
        # holders of only the lock grant can't see the removed post but can still lock it
        (Grant.POST_LOCK, "/~anime/abc123/mod/lock", "Lock comments"),
    ],
)
def test_mod_menu_hidden_removed_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    grant: Grant,
    control: str,
    word: str,
) -> None:
    log_in(make_viewer(grant))
    post = make_post(title="Secret title", removed_at=DELETED_AT, removal_reason="spam")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert "Secret title" not in text
    tools = mod_tools(text)
    assert f"<summary>{word}</summary>" in tools
    assert f'action="{control}"' in tools
    assert [c for c in CONTROLS if c in tools] == [control]


@pytest.mark.parametrize("grant", [Grant.USER_BAN, Grant.POST_MOVE])
def test_mod_menu_absent_on_hidden_removed_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    grant: Grant,
) -> None:
    # neither grant shows the holder a removed post
    log_in(make_viewer(grant))
    post = make_post(removed_at=DELETED_AT, removal_reason="spam")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert 'class="post-mod-menu"' not in text
    assert "/mod/bans" not in text
    assert "/mod/move" not in text
    assert "/mod/move" not in listing_row(client, post_service, post)


@pytest.mark.parametrize("grant", [Grant.POST_REMOVE, Grant.POST_LOCK, Grant.POST_MOVE])
def test_mod_menu_deleted_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    grant: Grant,
) -> None:
    log_in(make_viewer(grant))
    post = make_post(deleted_at=DELETED_AT, locked_at=DELETED_AT)
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert 'class="post-mod-menu"' not in text
    # comments on a deleted post are closed anyway, so the lock isn't mentioned
    assert "Comments are locked." not in text
    assert "/mod/move" not in text
    assert "/mod/move" not in listing_row(client, post_service, post)


@pytest.mark.parametrize(
    ("author_id", "distinguished_as"), [(8, DistinguishedAs.MODERATOR), (7, None)]
)
def test_mod_menu_deleted_post_admin(
    client: TestClient,
    admin: Viewer,
    post_service: MagicMock,
    comment_service: MagicMock,
    author_id: int,
    distinguished_as: DistinguishedAs | None,
) -> None:
    # someone else's distinguished post, then the admin's own
    post = make_post(
        user=make_user(id=author_id),
        distinguished_as=distinguished_as,
        deleted_at=DELETED_AT,
        admin_deleted=True,
    )
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>text</p>", [], 0)

    text = client.get(post.url_path).text

    assert "<p>text</p>" in text
    tools = mod_tools(text)
    assert POST_NOTE_CONTROL in tools
    assert "mod/delete" not in tools
    assert "mod/remove" not in tools
    assert "mod/lock" not in tools
    assert "/mod/move" not in text
    assert "distinguish-control" not in text
    assert "grant-edit-control" not in text


def test_mod_menu_absent_for_deleted_author(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.USER_BAN))
    post = make_post(user=make_user(id=8, username=None, deleted_at=DELETED_AT))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "/mod/bans" not in text
    assert 'class="post-mod-menu"' not in text


@pytest.mark.parametrize("author_id", [3, 7])
def test_mod_menu_move(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    author_id: int,
) -> None:
    # on someone else's post and the holder's own
    log_in(make_viewer(Grant.POST_MOVE))
    post = make_post(user=make_user(id=author_id))
    post_service.post.return_value = post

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


@pytest.mark.parametrize("author_id", [3, 7])
def test_mod_menu_move_listing(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    author_id: int,
) -> None:
    log_in(make_viewer(Grant.POST_MOVE))

    row = listing_row(client, post_service, make_post(user=make_user(id=author_id)))

    tools = row[row.index('<details class="post-mod-menu" name="actions-post-abc123">') :]
    assert (
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Move</summary>' in tools
    )
    form = form_part(tools, "move-form-post-abc123")
    assert form.startswith(
        f'<form id="move-form-post-abc123" method="post" action="{MOVE_URL}" {hx_form(MOVE_URL)}>'
    )
    assert 'name="group" required>' in form
    assert re.findall(r"<option.*</option>", form) == [
        '<option value=""></option>',
        '<option value="manga">~manga</option>',
    ]
    assert 'name="reason" type="text" maxlength="500"' in form
    assert '<button class="btn btn-primary" type="submit">Move</button>' in form


def test_listing_approve_no_back(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    report_service: MagicMock,
    post: Post,
) -> None:
    log_in(make_viewer(Grant.REPORTS))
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
    # its route reads the listing out of Referer
    assert 'name="back"' not in form_part(row, "item-approve-post-abc123")


# moderation actions


@pytest.mark.parametrize(
    ("action", "method", "state"),
    [
        ("remove", "set_post_removed", {"removed": True}),
        ("restore", "set_post_removed", {"removed": False}),
        ("lock", "set_post_locked", {"locked": True}),
        ("unlock", "set_post_locked", {"locked": False}),
    ],
)
def test_moderate_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    action: str,
    method: str,
    state: dict[str, bool],
) -> None:
    holder = log_in(make_viewer(Grant.POST_REMOVE, Grant.POST_LOCK))
    getattr(moderation_service, method).return_value = post

    response = client.post(f"/~manga/ABC123/mod/{action}", data={"reason": "spam"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    assert moderation_service.mock_calls == [
        getattr(call, method)(actor=holder, slug="ABC123", reason="spam", origin=ORIGIN, **state)
    ]


def test_moderate_post_delete(
    client: TestClient, admin: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.admin_delete_post.return_value = make_post(deleted_at=DELETED_AT)

    response = client.post("/~manga/ABC123/mod/delete", data={"reason": "illegal"})

    assert response.status_code == 303
    # a deleted post's path has no title
    assert response.headers["location"] == "/~anime/abc123"
    assert moderation_service.mock_calls == [
        call.admin_delete_post(actor=admin, slug="ABC123", reason="illegal", origin=ORIGIN)
    ]


@pytest.mark.parametrize(
    ("action", "data", "distinguished_as"),
    [
        ("distinguish", {}, DistinguishedAs.MODERATOR),
        ("distinguish", {"as": "moderator"}, DistinguishedAs.MODERATOR),
        ("distinguish", {"as": "admin", "reason": "ignored"}, DistinguishedAs.ADMIN),
        ("undistinguish", {"as": "admin"}, None),
    ],
)
def test_distinguish_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    action: str,
    data: dict[str, str],
    distinguished_as: DistinguishedAs | None,
) -> None:
    holder = log_in(make_viewer(Grant.DISTINGUISH))
    moderation_service.set_post_distinguished.return_value = post

    response = client.post(f"/~manga/ABC123/mod/{action}", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    assert moderation_service.mock_calls == [
        call.set_post_distinguished(
            actor=holder, slug="ABC123", distinguished_as=distinguished_as, origin=ORIGIN
        )
    ]


def test_distinguish_post_bad_value(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))

    response = client.post("/~anime/abc123/mod/distinguish", data={"as": "owner"})

    assert response.status_code == 422
    moderation_service.set_post_distinguished.assert_not_awaited()


def test_moderate_post_unknown_action(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE))

    assert client.post("/~anime/abc123/mod/explode").status_code == 404
    moderation_service.set_post_removed.assert_not_awaited()


@pytest.mark.parametrize(
    ("action", "method", "error", "status_code"),
    [
        ("remove", "set_post_removed", NotAllowed(), 403),
        ("remove", "set_post_removed", PostNotFound("abc123"), 404),
        ("remove", "set_post_removed", ValueError("Bad reason."), 422),
        ("lock", "set_post_locked", NotAllowed(), 403),
        ("lock", "set_post_locked", ValueError("Bad reason."), 422),
        ("delete", "admin_delete_post", NotAllowed(), 403),
        ("delete", "admin_delete_post", PostNotFound("abc123"), 404),
        ("delete", "admin_delete_post", ValueError("Bad reason."), 422),
        ("distinguish", "set_post_distinguished", NotAllowed(), 403),
        ("distinguish", "set_post_distinguished", PostNotFound("abc123"), 404),
    ],
)
def test_moderate_post_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    action: str,
    method: str,
    error: Exception,
    status_code: int,
) -> None:
    getattr(moderation_service, method).side_effect = error

    response = client.post(f"/~anime/abc123/mod/{action}")

    assert response.status_code == status_code
    # the error page
    assert "<html" in response.text


@pytest.mark.parametrize("action", ["remove", "restore", "lock", "unlock", "delete"])
@pytest.mark.parametrize("headers", [{}, referer(LISTING_BACK), referer("/~anime/abc123")])
def test_moderate_post_htmx_invalid_reason(
    client: TestClient,
    admin: Viewer,
    moderation_service: MagicMock,
    action: str,
    headers: dict[str, str],
) -> None:
    error = ValueError("Reasons can't contain line breaks or control characters.")
    moderation_service.set_post_removed.side_effect = error
    moderation_service.set_post_locked.side_effect = error
    moderation_service.admin_delete_post.side_effect = error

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


# where a moderation action returns to


@pytest.mark.parametrize(
    ("action", "origin"),
    [
        ("remove", "/~anime?sort=new"),
        ("remove", USER_PAGE_BACK),
        ("remove", BOOKMARKS_BACK),
        ("remove", VOTES_BACK),
        ("remove", "/mod/reports?after=abc123"),
        ("remove", "/mod/mail/cv2abc34"),
        ("lock", "/mod/reports?after=abc123"),
        ("restore", "/mod/mail/cv2abc34"),
    ],
)
def test_moderate_post_origin(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    action: str,
    origin: str,
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE, Grant.POST_LOCK))
    moderation_service.set_post_removed.return_value = post
    moderation_service.set_post_locked.return_value = post

    response = client.post(f"/~anime/abc123/mod/{action}", headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == origin


@pytest.mark.parametrize(
    "headers",
    [
        referer("/~anime/abc123"),
        referer("/~anime/abc123/some_title"),
        referer("//evil.example"),
        referer("/\\evil"),
        referer("/~anime?sort=junk"),
        {"referer": "https://evil.example/"},
        {"referer": "http://user@testserver/"},
        {"referer": "http://testserver.evil.example/~anime"},
    ],
)
def test_moderate_post_origin_ignored(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    headers: dict[str, str],
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE))
    moderation_service.set_post_removed.return_value = post

    response = client.post("/~anime/abc123/mod/remove", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


@pytest.mark.parametrize(
    ("action", "origin"),
    [("lock", "/mod/reports?after=abc123"), ("restore", "/mod/mail/cv2abc34")],
)
def test_moderate_post_htmx_mod_page(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    post: Post,
    action: str,
    origin: str,
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE, Grant.POST_LOCK))
    moderation_service.set_post_locked.return_value = post
    moderation_service.set_post_removed.return_value = post

    response = client.post(
        f"/~anime/abc123/mod/{action}", data={"reason": ""}, headers={**HTMX, **referer(origin)}
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == origin


@pytest.mark.parametrize(
    ("action", "method"),
    [
        ("remove", "set_post_removed"),
        ("restore", "set_post_removed"),
        ("lock", "set_post_locked"),
        ("unlock", "set_post_locked"),
        ("delete", "admin_delete_post"),
    ],
)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        referer("/~anime/abc123"),
        referer("/~anime/abc123/some_title"),
        {"referer": "http://evil.example/~anime"},
    ],
)
def test_moderate_post_htmx_reloads(
    client: TestClient,
    admin: Viewer,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    method: str,
    headers: dict[str, str],
) -> None:
    getattr(moderation_service, method).return_value = post

    response = client.post(f"/~anime/abc123/mod/{action}", headers={**HTMX, **headers})

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


@pytest.mark.parametrize(
    ("action", "distinguished_as"),
    [("distinguish", DistinguishedAs.MODERATOR), ("undistinguish", None)],
)
@pytest.mark.parametrize("headers", [{}, referer("/~anime/abc123/some_title")])
def test_moderate_post_htmx_distinguish_swaps_article(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    action: str,
    distinguished_as: DistinguishedAs | None,
    headers: dict[str, str],
) -> None:
    holder = log_in(make_viewer(Grant.DISTINGUISH))
    author = make_user(id=7, username="MyUser")
    post = make_post(user=author, distinguished_as=distinguished_as)
    moderation_service.set_post_distinguished.return_value = post
    mod_log_service.post_log.return_value = [make_log_entry(actor=author)]

    response = client.post(f"/~anime/abc123/mod/{action}", headers={**HTMX, **headers})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post')
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in response.text
    assert "<summary>Post log (1)</summary>" in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


# htmx actions on a listing swap the item


@pytest.mark.parametrize(
    ("action", "removed_at", "next_action", "word"),
    [("remove", DELETED_AT, "restore", "Restore"), ("restore", None, "remove", "Remove")],
)
@pytest.mark.parametrize("origin", [LISTING_BACK, USER_PAGE_BACK])
def test_moderate_post_htmx_listing_removal(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    report_service: MagicMock,
    mod_note_service: MagicMock,
    action: str,
    removed_at: datetime | None,
    next_action: str,
    word: str,
    origin: str,
) -> None:
    holder = log_in(make_viewer(Grant.POST_REMOVE))
    post = make_post(user=make_user(id=3), removed_at=removed_at)
    moderation_service.set_post_removed.return_value = post

    text = listing_item(
        client.post(f"/~anime/abc123/mod/{action}", headers={**HTMX, **referer(origin)})
    )

    removed = removed_at is not None
    assert ('<span class="removed-label">Removed</span>' in text) is removed
    assert re.findall(r"<summary>(Remove|Restore)</summary>", text) == [word]
    # the next action reads the listing out of Referer again
    assert 'name="back"' not in form_part(text, f"{next_action}-form-post-abc123")
    report_service.listing_reports.assert_awaited_once_with(holder, [post])
    mod_note_service.summaries.assert_awaited_once_with(holder, {3})


def test_moderate_post_htmx_listing_admin_delete(
    client: TestClient, admin: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.admin_delete_post.return_value = make_post(
        deleted_at=DELETED_AT, admin_deleted=True
    )

    text = listing_item(client.post("/~anime/abc123/mod/delete", headers=LISTING_HTMX))

    assert '<span class="deleted-label">Deleted by an admin</span>' in text


def test_moderate_post_htmx_listing_lock(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    vote_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.POST_LOCK))
    post = make_post(id=1, locked_at=DELETED_AT, vote_count=3)
    moderation_service.set_post_locked.return_value = post
    vote_service.state.return_value = VoteState(
        open_post_ids=frozenset({1}), post_ids=frozenset({1})
    )

    text = listing_item(client.post("/~anime/abc123/mod/lock", headers=LISTING_HTMX))

    assert "<summary>Unlock comments</summary>" in text
    assert post_vote_form(3, voted=True) in text
    vote_service.state.assert_awaited_once_with(holder, posts=[post])


def test_moderate_post_htmx_listing_distinguish(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))
    moderation_service.set_post_distinguished.return_value = make_post(
        user=make_user(id=7, username="MyUser"), distinguished_as=DistinguishedAs.MODERATOR
    )

    text = listing_item(client.post("/~anime/abc123/mod/distinguish", headers=LISTING_HTMX))

    assert '<span class="official-label official-moderator">' in text
    assert "Undistinguish" in text
    # the item also has the author's delete and tags forms
    assert 'name="back"' not in text


def test_moderate_post_htmx_listing_without_referer(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.DISTINGUISH))
    moderation_service.set_post_distinguished.return_value = make_post(
        distinguished_as=DistinguishedAs.MODERATOR
    )
    # Referer can be stripped, but htmx also sends the page's URL itself
    headers = {**HTMX, "hx-current-url": "http://testserver/~anime?sort=new"}

    text = listing_item(client.post("/~anime/abc123/mod/distinguish", headers=headers))

    assert '<span class="official-label official-moderator">' in text


@pytest.mark.parametrize("back", [BOOKMARKS_BACK, VOTES_BACK])
def test_moderate_post_htmx_from_bookmarks_or_votes(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    back: str,
) -> None:
    holder = log_in(make_viewer(Grant.POST_REMOVE))
    post = make_post(removed_at=DELETED_AT)
    moderation_service.set_post_removed.return_value = post
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({post.id}))

    text = listing_item(client.post("/~anime/abc123/mod/remove", headers={**HTMX, **referer(back)}))

    assert '<span class="removed-label">Removed</span>' in text
    assert ">Unbookmark</button>" in text
    bookmark_service.state.assert_awaited_once_with(holder, posts=[post])


def test_moderate_post_htmx_from_ignored(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    ignore_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.POST_REMOVE))
    post = make_post(removed_at=DELETED_AT)
    moderation_service.set_post_removed.return_value = post
    ignore_service.ignored.return_value = frozenset({post.id})

    text = listing_item(
        client.post(
            "/~anime/abc123/mod/remove",
            headers={**HTMX, **referer("/ignored?after=1734567890123456")},
        )
    )

    assert '<span class="removed-label">Removed</span>' in text
    assert ">Unignore</button>" in text
    ignore_service.ignored.assert_awaited_once_with(holder, [post])


# moving


# the move changes the post page's URL, so it can't return to the one in Referer
@pytest.mark.parametrize("headers", [{}, referer("/~anime/abc123/ngnl_season_2_announced")])
def test_move_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    headers: dict[str, str],
) -> None:
    holder = log_in(make_viewer(Grant.POST_MOVE))
    moderation_service.move_post.return_value = make_post(group=Group(id=2, path="manga"))

    response = client.post(MOVE_URL, data={"group": "manga", "reason": "x"}, headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == "/~manga/abc123/ngnl_season_2_announced"
    assert moderation_service.mock_calls == [
        call.move_post(actor=holder, slug="abc123", group_path="manga", reason="x", origin=ORIGIN)
    ]


@pytest.mark.parametrize("headers", [{}, referer("/~anime/abc123/ngnl_season_2_announced")])
def test_move_post_htmx(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    headers: dict[str, str],
) -> None:
    holder = log_in(make_viewer(Grant.POST_MOVE))
    moderation_service.move_post.return_value = make_post(group=Group(id=2, path="manga"))

    response = client.post(
        MOVE_URL, data={"group": "manga", "reason": "x"}, headers={**HTMX, **headers}
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~manga/abc123/ngnl_season_2_announced"
    assert moderation_service.mock_calls == [
        call.move_post(actor=holder, slug="abc123", group_path="manga", reason="x", origin=ORIGIN)
    ]


def test_move_post_htmx_listing(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.POST_MOVE))
    moderation_service.move_post.return_value = make_post(group=Group(id=2, path="manga"))

    text = listing_item(
        client.post(MOVE_URL, data={"group": "manga"}, headers={**HTMX, **referer("/~anime")})
    )

    assert '<a href="/~manga">~manga</a>' in text
    # the next move is from the new group
    form = form_part(text, "move-form-post-abc123")
    assert 'action="/~manga/abc123/mod/move"' in form
    assert re.findall(r'<option value="([^"]+)"', form) == ["anime"]


def test_move_post_from_queue(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.POST_MOVE, Grant.REPORTS))
    moderation_service.move_post.return_value = make_post(group=Group(id=2, path="manga"))

    response = client.post(MOVE_URL, data={"group": "manga"}, headers=referer("/mod/reports"))

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (GroupNotFound(""), 404),
        (PostNotFound("abc123"), 404),
        (PostingRestricted("manga"), 403),
        (ValueError("Bad reason."), 422),
    ],
)
def test_move_post_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    status_code: int,
) -> None:
    moderation_service.move_post.side_effect = error

    # a missing group reaches the service as ""
    response = client.post(MOVE_URL)

    assert response.status_code == status_code
    assert "<html" in response.text
    moderation_service.move_post.assert_awaited_once_with(
        actor=logged_in, slug="abc123", group_path="", reason="", origin=ORIGIN
    )


def test_move_post_htmx_invalid_reason(
    client: TestClient, log_in: Callable[[Viewer], Viewer], moderation_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.POST_MOVE))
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
