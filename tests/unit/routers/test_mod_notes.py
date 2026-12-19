from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.mod_notes import ModNoteNotFound
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, Group, ModNote, Post, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.mod_note import ModNoteType
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.mod_notes import ModNoteInvalid, ModNoteSummary, ModNoteView

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")
AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
SUBJECT = User(id=3, username="SomeOne")
POST = Post(id=1, slug="abc123", title="A post", group=Group(path="anime"))
COMMENT = Comment(id=11, slug="k3x9qa")
HTMX = {"hx-request": "true"}


@pytest.fixture
def holder(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(
        id=7, username="MyUser", is_admin=False, grants=frozenset({Grant.USER_MOD_NOTES}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _note(**values: object) -> ModNote:
    note = ModNote(
        id=41,
        slug="nt1234",
        user_id=3,
        author_id=7,
        type="spam_warning",
        text="links to spam",
        created_at=AT,
    )
    set_committed_value(note, "author", User(id=7, username="MyUser"))
    set_committed_value(note, "subject", SUBJECT)
    set_committed_value(note, "post", values.pop("post", None))
    set_committed_value(note, "comment", values.pop("comment", None))
    for name, value in values.items():
        setattr(note, name, value)
    return note


def _invalid(**values: str) -> ModNoteInvalid:
    return ModNoteInvalid(
        SUBJECT,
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


def test_history_refused(
    client: TestClient, logged_in: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.history.side_effect = NotAllowed

    assert client.get("/mod/notes/SomeOne").status_code == 403


def test_history_unknown_user(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.history.side_effect = UserNotFound("nobody")

    assert client.get("/mod/notes/nobody").status_code == 404


def test_history_renders(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    on_comment = _note(slug="nt0003", comment_id=11)
    on_post = _note(slug="nt0002", type="general", text="good catch", post_id=1, author_id=5)
    hidden = _note(slug="nt0001", type="retired_type", text=None, post_id=1)
    mod_note_service.history.return_value = (
        SUBJECT,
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


def test_history_empty(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.history.return_value = (SUBJECT, [])

    response = client.get("/mod/notes/SomeOne")

    assert "No notes yet." in response.text
    assert '<span class="mod-notes-total">(0)</span>' in response.text


def test_history_redirects_to_canonical_case(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.history.return_value = (SUBJECT, [])

    response = client.get("/mod/notes/someone")

    assert response.status_code == 301
    assert response.headers["location"] == "/mod/notes/SomeOne"


# adding


def test_add_unknown_type(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    response = client.post("/mod/notes/SomeOne", data={"type": "praise", "text": "x"})

    assert response.status_code == 422
    mod_note_service.add.assert_not_awaited()


def test_add_passes_values(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.add.return_value = _note()

    client.post("/mod/notes/someone", data={"type": "spam_warning", "text": " x ", "post": ""})

    mod_note_service.add.assert_awaited_once_with(
        actor=holder,
        username="someone",
        note_type=ModNoteType.SPAM_WARNING,
        text=" x ",
        post_slug=None,
        comment_slug=None,
        origin=ORIGIN,
    )


def test_add_defaults_to_general(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()

    client.post("/mod/notes/SomeOne", data={"text": "x"})

    assert mod_note_service.add.await_args.kwargs["note_type"] == ModNoteType.GENERAL


def test_add_redirects_to_history(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()

    response = client.post("/mod/notes/someone", data={"type": "ban"})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/notes/SomeOne"


def test_add_redirects_to_post(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note(post=POST)

    response = client.post("/mod/notes/SomeOne", data={"type": "ban", "post": "ABC123"})

    assert response.headers["location"] == POST.url_path
    # lowercased, as slugs are stored
    assert mod_note_service.add.await_args.kwargs["post_slug"] == "abc123"


def test_add_redirects_to_comment(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note(post=POST, comment=COMMENT)

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "ban", "post": "abc123", "comment": "k3x9qa"}
    )

    assert response.headers["location"] == f"{POST.url_path}#comment-k3x9qa"
    assert mod_note_service.add.await_args.kwargs["comment_slug"] == "k3x9qa"


def test_add_refused(client: TestClient, logged_in: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.add.side_effect = NotAllowed

    assert client.post("/mod/notes/SomeOne", data={"type": "ban"}).status_code == 403


def test_add_unknown_item(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.add.side_effect = CommentNotFound("k3x9qa")

    response = client.post(
        "/mod/notes/SomeOne", data={"type": "ban", "post": "abc123", "comment": "k3x9qa"}
    )

    assert response.status_code == 404


def test_add_invalid_rerenders_history(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.side_effect = _invalid(text="typed words", post="abc123", comment="k3x9qa")
    mod_note_service.history.return_value = (SUBJECT, [])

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
        "/mod/notes/SomeOne", data={"type": "general", "post": "abc123"}, headers=HTMX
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
    assert "Notes on" not in text
    mod_note_service.history.assert_not_awaited()


@pytest.mark.parametrize(
    ("note", "data", "badge_id", "control_id", "group"),
    [
        (_note(), {}, "mod-note-badge-user", "user", ""),
        (
            _note(post=POST),
            {"post": "abc123"},
            "mod-note-badge-post-abc123",
            "post-abc123",
            ' name="mod-post-abc123"',
        ),
        (
            _note(post=POST, comment=COMMENT),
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
    note: ModNote,
    data: dict[str, str],
    badge_id: str,
    control_id: str,
    group: str,
) -> None:
    mod_note_service.add.return_value = note
    mod_note_service.summary.return_value = ModNoteSummary(
        4, "spam_warning", "Spam warning", "links to spam", AT
    )

    response = client.post(
        "/mod/notes/someone", data={"type": "spam_warning", "text": "x"} | data, headers=HTMX
    )

    assert response.status_code == 200
    text = response.text
    # on a post or comment the control joins its Mod menu group
    assert text.lstrip().startswith(
        f'<details id="mod-note-control-{control_id}" class="mod-note-control"{group}>'
    )
    assert 'value=""' in text
    assert "form-error" not in text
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
    mod_note_service.delete.return_value = SUBJECT

    response = client.post("/mod/notes/someone/NT1234/delete")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/notes/SomeOne"
    mod_note_service.delete.assert_awaited_once_with(
        actor=holder, username="someone", slug="NT1234", origin=ORIGIN
    )


def test_delete_refused(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.delete.side_effect = NotAllowed

    assert client.post("/mod/notes/SomeOne/nt1234/delete").status_code == 403


def test_delete_unknown(client: TestClient, holder: Viewer, mod_note_service: MagicMock) -> None:
    mod_note_service.delete.side_effect = ModNoteNotFound("nt1234")

    assert client.post("/mod/notes/SomeOne/nt1234/delete").status_code == 404


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_history_header_context(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.history.return_value = (SUBJECT, [])

    header = _header(client.get("/mod/notes/SomeOne").text)

    assert '<a href="/user/SomeOne">SomeOne</a>' in header


@pytest.mark.parametrize(
    ("referer", "location"),
    [
        ("http://testserver/~anime?sort=new", "/~anime?sort=new"),
        ("http://testserver/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        # the post page: the item's own branch
        ("http://testserver/~anime/abc123/a_post", POST.url_path),
        ("https://evil.example/~anime", POST.url_path),
        ("http://testserver/~anime?sort=junk", POST.url_path),
        (None, POST.url_path),
    ],
)
def test_add_returns_to_origin(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    referer: str | None,
    location: str,
) -> None:
    mod_note_service.add.return_value = _note(post=POST)

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123"},
        headers={"referer": referer} if referer else {},
    )

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize(
    ("referer", "location"),
    [
        ("http://testserver/~anime/abc123", f"{POST.url_path}#comment-k3x9qa"),
        ("http://testserver/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
    ],
)
def test_add_comment_note_returns_to_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock, referer: str, location: str
) -> None:
    mod_note_service.add.return_value = _note(post=POST, comment=COMMENT)

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123", "comment": "k3x9qa"},
        headers={"referer": referer},
    )

    assert response.headers["location"] == location


def test_add_user_note_without_origin(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note()

    # the notes page isn't an origin
    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban"},
        headers={"referer": "http://testserver/mod/notes/SomeOne"},
    )

    assert response.headers["location"] == "/mod/notes/SomeOne"


def test_add_back_wins_over_referer(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note(post=POST)

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123", "back": "/~anime?sort=new"},
        headers={"referer": "http://testserver/mod/notes/SomeOne"},
    )

    assert response.headers["location"] == "/~anime?sort=new"


def test_add_htmx_control_without_back(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.return_value = _note(post=POST)

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "ban", "post": "abc123"},
        headers=HTMX | {"referer": "http://testserver/~anime?sort=new"},
    )

    assert response.status_code == 200
    assert '<details id="mod-note-control-post-abc123"' in response.text
    assert 'name="back"' not in response.text


def test_add_invalid_htmx_control_without_back(
    client: TestClient, holder: Viewer, mod_note_service: MagicMock
) -> None:
    mod_note_service.add.side_effect = _invalid(text="", post="abc123")

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "general", "post": "abc123"},
        headers=HTMX | {"referer": "http://testserver/~anime?sort=new"},
    )

    assert response.status_code == 422
    assert 'name="back"' not in response.text


@pytest.mark.parametrize(
    ("referer", "written"),
    [
        ("http://testserver/~anime?sort=new&utm=x", "/~anime?sort=new"),
        ("http://testserver/~anime/abc123", "/~anime/abc123"),
        ("http://evil.example/~anime", None),
        (None, None),
    ],
)
def test_add_invalid_writes_origin(
    client: TestClient,
    holder: Viewer,
    mod_note_service: MagicMock,
    referer: str | None,
    written: str | None,
) -> None:
    mod_note_service.add.side_effect = _invalid(text="", post="abc123")
    mod_note_service.history.return_value = (SUBJECT, [])

    response = client.post(
        "/mod/notes/SomeOne",
        data={"type": "general", "post": "abc123"},
        headers={"referer": referer} if referer else {},
    )

    assert response.status_code == 422
    assert "Mod notes on SomeOne" in response.text
    if written is None:
        assert 'name="back"' not in response.text
    else:
        assert f'<input type="hidden" name="back" value="{written}">' in response.text
