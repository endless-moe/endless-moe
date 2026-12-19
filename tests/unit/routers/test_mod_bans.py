from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Ban, Comment, Group, Post, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bans import BanHistory, BanInvalid

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")
AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
SUBJECT = User(id=3, username="SomeOne")
MOD = User(id=8, username="ModUser")


@pytest.fixture
def holder(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(
        id=7, username="MyUser", is_admin=False, grants=frozenset({Grant.USER_BAN}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _ban(**values: object) -> Ban:
    ban = Ban(id=51, created_at=AT, expires_at=None, reason=None, message=None, lifted_at=None)
    set_committed_value(ban, "banned_by", MOD)
    set_committed_value(ban, "lifted_by", values.pop("lifted_by", None))
    set_committed_value(ban, "post", values.pop("post", None))
    set_committed_value(ban, "comment", values.pop("comment", None))
    for name, value in values.items():
        setattr(ban, name, value)
    return ban


def _history(
    active: Ban | None = None,
    earlier: list[Ban] | None = None,
    conversation_slugs: dict[int, str] | None = None,
) -> BanHistory:
    return BanHistory(SUBJECT, active, earlier or [], conversation_slugs or {})


def _text(response_text: str) -> str:
    return " ".join(response_text.split())


@pytest.fixture(autouse=True)
def _default_history(ban_service: MagicMock) -> None:
    ban_service.history.return_value = _history()


# logged out


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/mod/bans/SomeOne"),
        ("post", "/mod/bans/SomeOne"),
        ("post", "/mod/bans/SomeOne/unban"),
    ],
)
def test_logged_out_redirects(
    client: TestClient, ban_service: MagicMock, method: str, path: str
) -> None:
    response = client.request(method, path, data={"duration": "7"} if method == "post" else None)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    ban_service.history.assert_not_awaited()
    ban_service.ban.assert_not_awaited()
    ban_service.unban.assert_not_awaited()


# the page


@pytest.mark.parametrize(("error", "status"), [(NotAllowed, 403), (UserNotFound, 404)])
def test_page_refused(
    client: TestClient,
    logged_in: Viewer,
    ban_service: MagicMock,
    error: type[Exception],
    status: int,
) -> None:
    ban_service.history.side_effect = error("SomeOne")

    response = client.get("/mod/bans/SomeOne")

    assert response.status_code == status


def test_page_redirects_to_canonical_username(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    response = client.get("/mod/bans/someone")

    assert response.status_code == 301
    assert response.headers["location"] == "/mod/bans/SomeOne"
    ban_service.history.assert_awaited_once_with(holder, "someone")


def test_page_without_ban(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    response = client.get("/mod/bans/SomeOne")

    assert response.status_code == 200
    text = _text(response.text)
    assert "<title>Bans: SomeOne" in text
    assert '<h1 class="heading-main">Bans: SomeOne</h1>' in text
    assert "Active ban" not in text
    assert "/unban" not in text
    assert "This replaces the current ban." not in text
    assert '<button class="btn btn-danger" type="submit">Ban</button>' in text
    assert '<option value="7" selected>7 days</option>' in text
    assert '<option value="1">1 day</option>' in text
    assert '<option value="permanent">Permanent</option>' in text
    assert 'maxlength="10000"' in text
    assert "Sent in the ban conversation." in text
    assert "No earlier bans." in text
    assert "Ban message" not in text
    assert 'name="post"' not in text
    assert 'name="comment"' not in text


def test_page_carries_item(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    response = client.get("/mod/bans/SomeOne?post=ABC123&comment=K3X9QA")

    text = _text(response.text)
    assert '<input type="hidden" name="post" value="abc123">' in text
    assert '<input type="hidden" name="comment" value="k3x9qa">' in text


def test_page_with_active_ban(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    post = Post(id=1, slug="abc123", title="A post", group=Group(path="anime"))
    active = _ban(
        expires_at=AT + timedelta(days=7),
        reason="spam links",
        message="Line one\nLine <two>",
        post=post,
        comment=Comment(slug="k3x9qa", text="x"),
    )
    ban_service.history.return_value = _history(active)

    response = client.get("/mod/bans/SomeOne")

    text = _text(response.text)
    assert "Active ban" in text
    assert '<a class="log-user" href="/user/ModUser">ModUser</a>' in text
    assert "2026-11-20 12:00 UTC" in text
    assert "2026-11-27 12:00 UTC" in text
    assert "spam links" in text
    # plain text, line breaks kept by CSS
    assert "Line one\nLine &lt;two&gt;" in response.text
    assert 'href="/~anime/abc123/a_post#comment-k3x9qa">comment</a>' in text
    assert 'action="/mod/bans/SomeOne/unban"' in text
    assert '<button class="btn btn-primary" type="submit">Unban</button>' in text
    assert "This replaces the current ban." in text
    assert '<button class="btn btn-danger" type="submit">Replace ban</button>' in text


def test_page_active_permanent_from_hidden_post(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    post = Post(id=1, slug="abc123", title="A post", group=Group(path="anime"), removed_at=AT)
    ban_service.history.return_value = _history(_ban(post=post))

    response = client.get("/mod/bans/SomeOne")

    text = _text(response.text)
    assert "<dt>Until</dt> <dd>Permanent</dd>" in text
    assert '<span class="ban-item">[removed]</span>' in text
    assert "/~anime/abc123" not in text
    assert "Internal reason</dt>" not in text


def test_page_earlier_bans(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    post = Post(id=1, slug="abc123", title="A post", group=Group(path="anime"))
    expired = _ban(
        created_at=AT - timedelta(days=40),
        expires_at=AT - timedelta(days=37),
        reason="first",
        post=post,
    )
    # lifted by the next ban after it ran out
    replaced_after_expiry = _ban(
        created_at=AT - timedelta(days=30),
        expires_at=AT - timedelta(days=29),
        lifted_at=AT - timedelta(days=20),
        lifted_by=MOD,
    )
    lifted = _ban(
        created_at=AT - timedelta(days=10),
        lifted_at=AT - timedelta(days=5),
        lifted_by=User(id=9, username="Lifter"),
        message="Bye",
    )
    ban_service.history.return_value = _history(None, [lifted, replaced_after_expiry, expired])

    response = client.get("/mod/bans/SomeOne")

    text = _text(response.text)
    assert "No earlier bans." not in text
    assert "Permanent by" in text
    assert (
        'lifted by <a class="log-user" href="/user/Lifter">Lifter</a>'
        ' <time datetime="2026-11-15T12:00:00+00:00">2026-11-15 12:00 UTC</time>'
    ) in text
    assert "1 day by" in text
    assert 'expired <time datetime="2026-10-22T12:00:00+00:00">' in text
    assert "3 days by" in text
    assert 'expired <time datetime="2026-10-14T12:00:00+00:00">' in text
    assert "Internal reason: first" in text
    assert '<p class="ban-message">Bye</p>' in text
    assert 'href="/~anime/abc123/a_post">post</a>' in text
    assert "Replace ban" not in text


def test_page_conversation_links(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    active = _ban(id=53, expires_at=AT + timedelta(days=7))
    lifted = _ban(id=52, lifted_at=AT - timedelta(days=5), lifted_by=MOD)
    # made before ban conversations existed
    older = _ban(id=51, lifted_at=AT - timedelta(days=9), lifted_by=MOD)
    ban_service.history.return_value = _history(
        active, [lifted, older], {53: "convaaaa", 52: "convbbbb"}
    )

    response = client.get("/mod/bans/SomeOne")

    text = _text(response.text)
    assert (
        '<dt>Conversation</dt> <dd> <a class="ban-conversation" href="/mod/mail/convaaaa">'
        "Ban message</a> </dd>"
    ) in text
    assert '<a class="ban-conversation" href="/mod/mail/convbbbb">Ban message</a>' in text
    assert text.count('class="ban-conversation"') == 2


def test_page_active_without_conversation(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    ban_service.history.return_value = _history(_ban(expires_at=AT + timedelta(days=7)))

    text = _text(client.get("/mod/bans/SomeOne").text)

    assert "<dt>Conversation</dt>" not in text


# banning


def _post_ban(client: TestClient, **data: str) -> object:
    return client.post("/mod/bans/SomeOne", data={"reason": "spam", "message": "Stop."} | data)


@pytest.mark.parametrize(
    ("data", "days"),
    [
        ({"duration": "1"}, 1),
        ({"duration": "3"}, 3),
        ({"duration": "7"}, 7),
        ({"duration": "30"}, 30),
        ({"duration": "custom", "custom_days": " 12 "}, 12),
        ({"duration": "custom", "custom_days": "3650"}, 3650),
        ({"duration": "permanent", "custom_days": "nonsense"}, None),
        # the custom field is ignored unless chosen
        ({"duration": "7", "custom_days": "0"}, 7),
    ],
)
def test_ban_duration_parsing(
    client: TestClient,
    holder: Viewer,
    ban_service: MagicMock,
    data: dict[str, str],
    days: int | None,
) -> None:
    response = client.post(
        "/mod/bans/SomeOne",
        data={"reason": "spam", "message": "Stop.", "post": "ABC123", "comment": "K3X9QA"} | data,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/bans/SomeOne"
    ban_service.ban.assert_awaited_once_with(
        actor=holder,
        username="SomeOne",
        days=days,
        reason="spam",
        message="Stop.",
        post_slug="abc123",
        comment_slug="k3x9qa",
        origin=ORIGIN,
    )


@pytest.mark.parametrize(
    "data",
    [
        {"duration": "custom"},
        {"duration": "custom", "custom_days": "0"},
        {"duration": "custom", "custom_days": "-3"},
        {"duration": "custom", "custom_days": "ten"},
        {"duration": "custom", "custom_days": "3651"},
        {"duration": "14"},
        {"duration": "forever"},
        {},
    ],
)
def test_ban_duration_refused(
    client: TestClient, holder: Viewer, ban_service: MagicMock, data: dict[str, str]
) -> None:
    response = client.post(
        "/mod/bans/SomeOne",
        data={"reason": "spam links", "message": "Please stop.", "post": "ABC123"} | data,
    )

    assert response.status_code == 422
    ban_service.ban.assert_not_awaited()
    ban_service.history.assert_awaited_once_with(holder, "SomeOne")
    text = _text(response.text)
    assert "Choose a duration, or enter a whole number of days from 1 to 3650." in text
    assert 'aria-describedby="ban-duration-error"' in text
    assert 'value="spam links"' in text
    assert ">Please stop.</textarea>" in text
    assert '<input type="hidden" name="post" value="abc123">' in text


def test_ban_duration_refused_keeps_custom(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    response = client.post("/mod/bans/SomeOne", data={"duration": "custom", "custom_days": "0"})

    text = _text(response.text)
    assert '<option value="custom" selected>' in text
    assert 'name="custom_days" type="number" min="1" max="3650" value="0"' in text


def test_ban_invalid(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    ban_service.ban.side_effect = BanInvalid(
        SUBJECT,
        {"reason": "x\x01", "message": "m"},
        {"reason": "Bad reason.", "message": "Bad message."},
    )

    response = client.post(
        "/mod/bans/SomeOne", data={"duration": "permanent", "reason": "bad", "message": "msg"}
    )

    assert response.status_code == 422
    text = _text(response.text)
    assert '<p class="form-error" id="ban-reason-error">Bad reason.</p>' in text
    assert '<p class="form-error" id="ban-message-error">Bad message.</p>' in text
    assert 'aria-describedby="ban-message-hint ban-message-error" aria-invalid="true"' in text
    assert '<option value="permanent" selected>' in text
    assert 'value="bad"' in text
    assert ">msg</textarea>" in text


@pytest.mark.parametrize(("error", "status"), [(NotAllowed, 403), (UserNotFound, 404)])
def test_ban_refused(
    client: TestClient, holder: Viewer, ban_service: MagicMock, error: type[Exception], status: int
) -> None:
    ban_service.ban.side_effect = error("SomeOne")

    response = client.post("/mod/bans/SomeOne", data={"duration": "7"})

    assert response.status_code == status


def test_ban_htmx_redirects(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    response = client.post(
        "/mod/bans/SomeOne", data={"duration": "7"}, headers={"hx-request": "true"}
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/mod/bans/SomeOne"


# unbanning


def test_unban(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    response = client.post("/mod/bans/SomeOne/unban", data={"reason": "appeal accepted"})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/bans/SomeOne"
    ban_service.unban.assert_awaited_once_with(
        actor=holder, username="SomeOne", reason="appeal accepted", origin=ORIGIN
    )


@pytest.mark.parametrize(
    ("referer", "location"),
    [
        ("http://testserver/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        # the bans page's own form
        ("http://testserver/mod/bans/SomeOne", "/mod/bans/SomeOne"),
        ("https://evil.example/mod/mail/cv2abc34", "/mod/bans/SomeOne"),
    ],
)
def test_unban_origin(
    client: TestClient, holder: Viewer, ban_service: MagicMock, referer: str, location: str
) -> None:
    response = client.post("/mod/bans/SomeOne/unban", headers={"referer": referer})

    assert response.status_code == 303
    assert response.headers["location"] == location


def test_unban_back_token_ignored(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    response = client.post("/mod/bans/SomeOne/unban", data={"back": "mail-cv2abc34"})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/bans/SomeOne"


def test_unban_no_reason(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    client.post("/mod/bans/SomeOne/unban")

    assert ban_service.unban.await_args.kwargs["reason"] == ""


def test_unban_invalid_reason(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    ban_service.unban.side_effect = ValueError("Reasons may be at most 500 characters.")
    ban_service.history.return_value = _history(_ban())

    response = client.post("/mod/bans/SomeOne/unban", data={"reason": "too long"})

    assert response.status_code == 422
    text = _text(response.text)
    assert (
        '<p class="form-error" id="unban-reason-error">Reasons may be at most 500 characters.</p>'
    ) in text
    assert 'value="too long" aria-invalid="true" aria-describedby="unban-reason-error"' in text


@pytest.mark.parametrize(("error", "status"), [(NotAllowed, 403), (UserNotFound, 404)])
def test_unban_refused(
    client: TestClient, holder: Viewer, ban_service: MagicMock, error: type[Exception], status: int
) -> None:
    ban_service.unban.side_effect = error("SomeOne")

    response = client.post("/mod/bans/SomeOne/unban")

    assert response.status_code == status


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_page_header_context(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    header = _header(client.get("/mod/bans/SomeOne").text)

    assert '<a href="/user/SomeOne">SomeOne</a>' in header


@pytest.mark.parametrize(
    ("referer", "back"),
    [
        # the team conversation's Bans link and the queue carry the origin
        ("http://testserver/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("http://testserver/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        # a link without an item from a profile or the log: the ban returns to the bans page
        ("http://testserver/user/SomeOne", None),
        ("http://testserver/mod/log", None),
        ("http://testserver/~anime", None),
    ],
)
def test_page_without_item_carries_mod_origin_only(
    client: TestClient,
    holder: Viewer,
    ban_service: MagicMock,
    referer: str,
    back: str | None,
) -> None:
    text = _text(client.get("/mod/bans/SomeOne", headers={"referer": referer}).text)

    if back is None:
        assert 'name="back"' not in text
    else:
        assert f'<input type="hidden" name="back" value="{back}">' in text


@pytest.mark.parametrize(
    ("referer", "back"),
    [
        ("http://testserver/~anime?sort=new&utm=x#top", "/~anime?sort=new"),
        ("http://testserver/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        # the post page: the ban returns to the bans page
        ("http://testserver/~anime/abc123/a_title", None),
        ("http://testserver.evil.example/~anime", None),
        ("http://testserver/~anime?sort=junk", None),
        (None, None),
    ],
)
def test_page_carries_origin(
    client: TestClient,
    holder: Viewer,
    ban_service: MagicMock,
    referer: str | None,
    back: str | None,
) -> None:
    response = client.get(
        "/mod/bans/SomeOne",
        params={"post": "abc123"},
        headers={"referer": referer} if referer else {},
    )

    text = _text(response.text)
    if back is None:
        assert 'name="back"' not in text
    else:
        assert f'<input type="hidden" name="back" value="{back}">' in text


def test_page_ignores_back_query(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    response = client.get("/mod/bans/SomeOne", params={"post": "abc123", "back": "/~anime"})

    assert 'name="back"' not in response.text


@pytest.mark.parametrize(
    ("back", "location"),
    [
        ("/~anime?sort=new&after=abc123", "/~anime?sort=new&after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", "/mod/bans/SomeOne"),
        ("//evil.example", "/mod/bans/SomeOne"),
        ("/\\evil", "/mod/bans/SomeOne"),
        ("/~anime?sort=junk", "/mod/bans/SomeOne"),
        ("mail-cv2abc34", "/mod/bans/SomeOne"),
    ],
)
def test_ban_back(
    client: TestClient, holder: Viewer, ban_service: MagicMock, back: str, location: str
) -> None:
    response = client.post(
        "/mod/bans/SomeOne",
        data={"duration": "permanent", "post": "abc123", "back": back},
        # the form's page; the written back wins
        headers={"referer": "http://testserver/mod/bans/SomeOne"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == location


def test_ban_invalid_keeps_back(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    response = client.post("/mod/bans/SomeOne", data={"duration": "9", "back": "/~anime"})

    assert response.status_code == 422
    assert '<input type="hidden" name="back" value="/~anime">' in _text(response.text)
