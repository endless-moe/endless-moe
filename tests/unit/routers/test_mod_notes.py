from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.mod_notes import ModNoteNotFound
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import ModNote, Post
from endless_moe.models.mod_note import ModNoteType
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.mod_notes import ModNoteInvalid, ModNoteSummary, ModNoteView
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.routers.pages import HTMX, LISTING_HTMX, ORIGIN, page_header, referer

AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def holder(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with only the mod notes grant."""
    return log_in(make_viewer(Grant.USER_MOD_NOTES))


@pytest.fixture
def mod_note_service(mod_note_service: MagicMock) -> MagicMock:
    mod_note_service.history.return_value = (make_user(), [])
    return mod_note_service


def _note(**values: object) -> ModNote:
    """Return a spam warning about SomeOne by MyUser, written from the user page."""
    fields: dict[str, object] = {
        "id": 41,
        "slug": "nt1234",
        "user_id": 3,
        "author_id": 7,
        "type": "spam_warning",
        "text": "links to spam",
        "created_at": AT,
        "author": make_user(id=7, username="MyUser"),
        "subject": make_user(),
        "post": None,
        "comment": None,
    }
    return ModNote(**(fields | values))


def _post_note() -> ModNote:
    """Return a note written from post abc123."""
    return _note(post=make_post(slug="abc123"))


def _comment_note() -> ModNote:
    """Return a note written from comment k3x9qa on post abc123."""
    post = make_post(slug="abc123")
    return _note(post=post, comment=make_comment(slug="k3x9qa", post=post))


def _invalid(**values: str) -> ModNoteInvalid:
    return ModNoteInvalid(
        make_user(),
        {"type": "general", "text": "  ", "post": "", "comment": ""} | values,
        {"text": "General notes need text."},
    )


# logged out


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/mod/notes/SomeOne"),
        ("post", "/mod/notes/SomeOne"),
        ("post", "/mod/notes/SomeOne/nt1234/delete"),
    ],
)
def test_logged_out_redirects(
    client: TestClient, mod_note_service: MagicMock, method: str, path: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    mod_note_service.history.assert_not_awaited()
    mod_note_service.add.assert_not_awaited()
    mod_note_service.delete.assert_not_awaited()


# history


@pytest.mark.parametrize(("error", "status"), [(NotAllowed, 403), (UserNotFound, 404)])
def test_history_refused(
    client: TestClient,
    logged_in: Viewer,
    mod_note_service: MagicMock,
    error: type[Exception],
    status: int,
) -> None:
    mod_note_service.history.side_effect = error("SomeOne")

    assert client.get("/mod/notes/SomeOne").status_code == status


def test_history_renders(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    on_comment = _note(slug="nt0003", comment_id=11)
    on_post = _note(slug="nt0002", type="general", text="good catch", post_id=1, author_id=5)
    hidden = _note(slug="nt0001", type="retired_type", text=None, post_id=1)
    mod_note_service.history.return_value = (
        make_user(),
        [
            ModNoteView(on_comment, "/~anime/abc123/a-post#comment-k3x9qa", None, True),
            ModNoteView(on_post, "/~anime/abc123/a-post", None, False),
            ModNoteView(hidden, None, "[removed]", True),
        ],
    )

    response = client.get("/mod/notes/SomeOne")

    assert response.status_code == 200
    text = response.text
    assert "<title>Mod notes on SomeOne - endless.moe</title>" in text
    assert "Mod notes on SomeOne" in text
    assert '<span class="mod-notes-total">(3)</span>' in text
    assert (
        '<form class="mod-note-form" method="post" action="/mod/notes/SomeOne" novalidate>' in text
    )
    assert '<option value="general" selected>General</option>' in text
    assert 'maxlength="1000"' in text
    assert '<span class="mod-note-type mod-note-spam_warning">Spam warning</span>' in text
    assert '<span class="mod-note-type mod-note-retired_type">retired_type</span>' in text
    assert "links to spam" in text
    assert '<a class="log-user" href="/user/MyUser">MyUser</a>' in text
    assert f'datetime="{AT.isoformat()}"' in text
    assert (
        '<a class="mod-note-item" href="/~anime/abc123/a-post#comment-k3x9qa">comment</a>' in text
    )
    assert '<a class="mod-note-item" href="/~anime/abc123/a-post">post</a>' in text
    assert '<span class="mod-note-item">[removed]</span>' in text
    assert 'action="/mod/notes/SomeOne/nt0003/delete"' in text
    assert 'action="/mod/notes/SomeOne/nt0002/delete"' not in text
    assert 'action="/mod/notes/SomeOne/nt0001/delete"' in text
    assert "This can't be undone." in text
    mod_note_service.history.assert_awaited_once_with(holder, "SomeOne")


def test_notes_history_empty(client: TestClient, holder: Viewer) -> None:
    text = client.get("/mod/notes/SomeOne").text

    assert '<a href="/user/SomeOne">SomeOne</a>' in page_header(text)
    assert "No notes yet." in text
    assert '<span class="mod-notes-total">(0)</span>' in text


def test_history_redirects_to_canonical_case(client: TestClient, holder: Viewer) -> None:
    response = client.get("/mod/notes/someone")

    assert response.status_code == 301
    assert response.headers["location"] == "/mod/notes/SomeOne"


# adding


def test_add_unknown_type(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    response = client.post("/mod/notes/SomeOne", data={"type": "praise", "text": "x"})

    assert response.status_code == 422
    mod_note_service.add.assert_not_awaited()


@pytest.mark.parametrize(
    ("data", "note_type"),
    [({"type": "spam_warning"}, ModNoteType.SPAM_WARNING), ({}, ModNoteType.GENERAL)],
    ids=["type", "default-type"],
)
def test_add_user_note(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    data: dict[str, str],
    note_type: ModNoteType,
) -> None:
    mod_note_service.add.return_value = _note()

    response = client.post("/mod/notes/someone", data={"text": " x ", "post": ""} | data)

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/notes/SomeOne"
    mod_note_service.add.assert_awaited_once_with(
        actor=holder,
        username="someone",
        note_type=note_type,
        text=" x ",
        post_slug=None,
        comment_slug=None,
        origin=ORIGIN,
    )


@pytest.mark.parametrize(
    "headers",
    [
        {},
        # the post page: the item's own branch
        referer("/~anime/abc123/a_post"),
        {"referer": "https://evil.example/~anime"},
        referer("/~anime?sort=junk"),
    ],
    ids=["no-referer", "post-page", "other-site", "bad-sort"],
)
def test_add_redirects_to_post(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    post: Post,
    headers: dict[str, str],
) -> None:
    mod_note_service.add.return_value = _note(post=post)

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "ban", "post": "ABC123"}, headers=headers
    )

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    # lowercased, as slugs are stored
    assert mod_note_service.add.await_args.kwargs["post_slug"] == "abc123"


@pytest.mark.parametrize(
    "headers", [{}, referer("/~anime/abc123")], ids=["no-referer", "post-page"]
)
def test_add_redirects_to_comment(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    post: Post,
    headers: dict[str, str],
) -> None:
    comment = make_comment(slug="k3x9qa", post=post)
    mod_note_service.add.return_value = _note(post=post, comment=comment)

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123", "comment": "k3x9qa"},
        headers=headers,
    )

    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    assert mod_note_service.add.await_args.kwargs["comment_slug"] == "k3x9qa"


@pytest.mark.parametrize(("error", "status"), [(NotAllowed, 403), (CommentNotFound, 404)])
def test_add_refused(
    client: TestClient,
    logged_in: Viewer,
    mod_note_service: MagicMock,
    error: type[Exception],
    status: int,
) -> None:
    mod_note_service.add.side_effect = error("k3x9qa")

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "ban", "post": "abc123", "comment": "k3x9qa"}
    )

    assert response.status_code == status


def test_add_invalid_rerenders_history(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.side_effect = _invalid(text="typed words", post="abc123", comment="k3x9qa")

    response = client.post(
        "/mod/notes/someone",
        data={"type": "general", "text": "typed words", "post": "abc123", "comment": "k3x9qa"},
    )

    assert response.status_code == 422
    text = response.text
    assert "Mod notes on SomeOne" in text
    assert (
        '<p class="form-error" id="mod-note-comment-k3x9qa-text-error">General notes need text.</p>'
        in text
    )
    assert 'value="typed words"' in text
    assert 'aria-invalid="true"' in text
    assert '<input type="hidden" name="post" value="abc123">' in text
    assert '<input type="hidden" name="comment" value="k3x9qa">' in text
    mod_note_service.history.assert_awaited_once_with(holder, "someone")


def test_add_invalid_htmx(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.add.side_effect = _invalid(text="typed", post="abc123")

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "general", "post": "abc123"}, headers=LISTING_HTMX
    )

    assert response.status_code == 422
    text = response.text
    assert text.lstrip().startswith(
        '<details id="mod-note-control-post-abc123" class="mod-note-control"'
        ' name="mod-post-abc123" open>'
    )
    assert "General notes need text." in text
    assert 'value="typed"' in text
    assert '<input type="hidden" name="post" value="abc123">' in text
    assert 'hx-target="closest details"' in text
    # a refusal morphs the open control in place; an add replaces it
    assert 'hx-swap="outerHTML"' in text
    assert 'hx-status:422="swap:outerMorph"' in text
    assert 'name="back"' not in text
    assert "Mod notes on" not in text
    mod_note_service.history.assert_not_awaited()


@pytest.mark.parametrize(
    ("build_note", "data", "badge_id", "control_id", "group"),
    [
        (_note, {}, "mod-note-badge-user", "user", ""),
        (
            _post_note,
            {"post": "abc123"},
            "mod-note-badge-post-abc123",
            "post-abc123",
            ' name="mod-post-abc123"',
        ),
        (
            _comment_note,
            {"post": "abc123", "comment": "K3X9QA"},
            "mod-note-badge-comment-k3x9qa",
            "comment-k3x9qa",
            ' name="mod-k3x9qa"',
        ),
    ],
)
def test_add_htmx_success(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    build_note: Callable[[], ModNote],
    data: dict[str, str],
    badge_id: str,
    control_id: str,
    group: str,
) -> None:
    mod_note_service.add.return_value = build_note()
    mod_note_service.summary.return_value = ModNoteSummary(
        4, "spam_warning", "Spam warning", "links to spam", AT
    )

    response = client.post(
        "/mod/notes/someone",
        data={"type": "spam_warning", "text": "x"} | data,
        headers=LISTING_HTMX,
    )

    assert response.status_code == 200
    text = response.text
    # on a post or comment the control joins its Mod menu group
    assert text.lstrip().startswith(
        f'<details id="mod-note-control-{control_id}" class="mod-note-control"{group}>'
    )
    assert 'value=""' in text
    assert "form-error" not in text
    assert 'name="back"' not in text
    assert 'action="/mod/notes/SomeOne"' in text
    assert f'<span id="{badge_id}" class="mod-note-badge-slot" hx-swap-oob="true">' in text
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/SomeOne"' in text
    assert '<span class="mod-note-badge-more">+3</span>' in text
    mod_note_service.summary.assert_awaited_once_with(holder, 3)


def test_add_htmx_badge_truncates(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()
    long_text = "a" * 30 + " " + "b" * 30
    mod_note_service.summary.return_value = ModNoteSummary(1, "ban", "Ban", long_text, AT)

    response = client.post("/mod/notes/SomeOne", data={"type": "ban"}, headers=HTMX)

    assert "a" * 30 + " " + "b" * 8 + "…</a>" in response.text
    assert f'title="Ban: {long_text} · ' in response.text
    assert "mod-note-badge-more" not in response.text


def test_add_htmx_badge_without_text(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()
    mod_note_service.summary.return_value = ModNoteSummary(1, "ban", "Ban", None, AT)

    response = client.post("/mod/notes/SomeOne", data={"type": "ban"}, headers=HTMX)

    assert 'title="Ban · ' in response.text
    assert ">Ban</a>" in response.text


def test_add_htmx_no_summary(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()

    response = client.post("/mod/notes/SomeOne", data={"type": "ban"}, headers=HTMX)

    assert (
        '<span id="mod-note-badge-user" class="mod-note-badge-slot" hx-swap-oob="true"></span>'
        in response.text
    )


# deleting


def test_delete_redirects(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.delete.return_value = make_user()

    response = client.post("/mod/notes/someone/NT1234/delete")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/notes/SomeOne"
    mod_note_service.delete.assert_awaited_once_with(
        actor=holder, username="someone", slug="NT1234", origin=ORIGIN
    )


@pytest.mark.parametrize(("error", "status"), [(NotAllowed, 403), (ModNoteNotFound, 404)])
def test_delete_refused(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    error: type[Exception],
    status: int,
) -> None:
    mod_note_service.delete.side_effect = error("nt1234")

    assert client.post("/mod/notes/SomeOne/nt1234/delete").status_code == status


@pytest.mark.parametrize("origin", ["/~anime?sort=new", "/mod/reports?after=abc123"])
def test_add_returns_to_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock, origin: str
) -> None:
    mod_note_service.add.return_value = _post_note()

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "ban", "post": "abc123"}, headers=referer(origin)
    )

    assert response.status_code == 303
    assert response.headers["location"] == origin


def test_add_comment_note_returns_to_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _comment_note()

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123", "comment": "k3x9qa"},
        headers=referer("/mod/mail/cv2abc34"),
    )

    assert response.headers["location"] == "/mod/mail/cv2abc34"


def test_add_user_note_without_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()

    # the notes page isn't an origin
    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban"},
        headers=referer("/mod/notes/SomeOne"),
    )

    assert response.headers["location"] == "/mod/notes/SomeOne"


def test_add_back_wins_over_referer(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _post_note()

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123", "back": "/~anime?sort=new"},
        headers=referer("/mod/notes/SomeOne"),
    )

    assert response.headers["location"] == "/~anime?sort=new"


@pytest.mark.parametrize(
    ("source", "written"),
    [
        ("/~anime?sort=new&utm=x", "/~anime?sort=new"),
        ("/~anime/abc123", "/~anime/abc123"),
    ],
)
def test_add_invalid_writes_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock, source: str, written: str
) -> None:
    mod_note_service.add.side_effect = _invalid(text="", post="abc123")

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "general", "post": "abc123"},
        headers=referer(source),
    )

    assert response.status_code == 422
    assert "Mod notes on SomeOne" in response.text
    assert f'<input type="hidden" name="back" value="{written}">' in response.text


@pytest.mark.parametrize(
    "headers", [{"referer": "http://evil.example/~anime"}, {}], ids=["other-site", "no-referer"]
)
def test_add_invalid_without_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock, headers: dict[str, str]
) -> None:
    mod_note_service.add.side_effect = _invalid(text="", post="abc123")

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "general", "post": "abc123"}, headers=headers
    )

    assert response.status_code == 422
    assert "Mod notes on SomeOne" in response.text
    assert 'name="back"' not in response.text
