from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Ban
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bans import BanHistory, BanInvalid
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.routers.pages import HTMX, ORIGIN, page_header, referer

AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def holder(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with only the grant to ban users."""
    return log_in(make_viewer(Grant.USER_BAN))


def _ban(**values: object) -> Ban:
    """Return a permanent ban by ModUser that's still active."""
    fields: dict[str, object] = {
        "id": 51,
        "created_at": AT,
        "banned_by": make_user(id=8, username="ModUser"),
        "lifted_by": None,
        "post": None,
        "comment": None,
    }
    return Ban(**(fields | values))


def _history(
    active: Ban | None = None,
    earlier: list[Ban] | None = None,
    conversation_slugs: dict[int, str] | None = None,
) -> BanHistory:
    """Return SomeOne's bans."""
    return BanHistory(make_user(), active, earlier or [], conversation_slugs or {})


def _text(response_text: str) -> str:
    return " ".join(response_text.split())


@pytest.fixture
def ban_service(ban_service: MagicMock) -> MagicMock:
    ban_service.history.return_value = _history()
    return ban_service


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
    response = client.request(method, path)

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


def test_ban_page_without_ban(client: TestClient, holder: Viewer) -> None:
    response = client.get("/mod/bans/SomeOne")

    assert response.status_code == 200
    assert '<a href="/user/SomeOne">SomeOne</a>' in page_header(response.text)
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


def test_page_carries_item(client: TestClient, holder: Viewer) -> None:
    response = client.get("/mod/bans/SomeOne?post=ABC123&comment=K3X9QA")

    text = _text(response.text)
    assert '<input type="hidden" name="post" value="abc123">' in text
    assert '<input type="hidden" name="comment" value="k3x9qa">' in text


def test_page_with_active_ban(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    post = make_post(slug="abc123", title="A post")
    active = _ban(
        expires_at=AT + timedelta(days=7),
        reason="spam links",
        message="Line one\nLine <two>",
        post=post,
        comment=make_comment(slug="k3x9qa", post=post),
    )
    ban_service.history.return_value = _history(active)

    response = client.get("/mod/bans/SomeOne")

    text = _text(response.text)
    assert "Active ban" in text
    assert '<a class="log-user" href="/user/ModUser">ModUser</a>' in text
    assert "2026-11-20 12:00 UTC" in text
    assert "2026-11-27 12:00 UTC" in text
    assert "spam links" in text
    # escaped as plain text. CSS keeps the line breaks
    assert "Line one\nLine &lt;two&gt;" in response.text
    assert 'href="/~anime/abc123/a_post#comment-k3x9qa">comment</a>' in text
    assert 'action="/mod/bans/SomeOne/unban"' in text
    assert '<button class="btn btn-primary" type="submit">Unban</button>' in text
    assert "This replaces the current ban." in text
    assert '<button class="btn btn-danger" type="submit">Replace ban</button>' in text
    assert "<dt>Conversation</dt>" not in text


def test_page_active_permanent_from_hidden_post(
    client: TestClient, holder: Viewer, ban_service: MagicMock
) -> None:
    post = make_post(slug="abc123", removed_at=AT)
    ban_service.history.return_value = _history(_ban(post=post))

    response = client.get("/mod/bans/SomeOne")

    text = _text(response.text)
    assert "<dt>Until</dt> <dd>Permanent</dd>" in text
    assert '<span class="ban-item">[removed]</span>' in text
    assert "/~anime/abc123" not in text
    assert "Internal reason</dt>" not in text


def test_page_earlier_bans(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    post = make_post(slug="abc123", title="A post")
    expired = _ban(
        created_at=AT - timedelta(days=40),
        expires_at=AT - timedelta(days=37),
        reason="first",
        post=post,
    )
    # replaced by another ban after it ran out, so it's shown as expired instead of lifted
    replaced_after_expiry = _ban(
        created_at=AT - timedelta(days=30),
        expires_at=AT - timedelta(days=29),
        lifted_at=AT - timedelta(days=20),
        lifted_by=make_user(),
    )
    lifted = _ban(
        created_at=AT - timedelta(days=10),
        lifted_at=AT - timedelta(days=5),
        lifted_by=make_user(id=9, username="Lifter"),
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
    lifted = _ban(id=52, lifted_at=AT - timedelta(days=5), lifted_by=make_user())
    # made before ban conversations existed
    older = _ban(id=51, lifted_at=AT - timedelta(days=9), lifted_by=make_user())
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


# banning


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
        data={
            "reason": "spam links",
            "message": "Please stop.",
            "post": "ABC123",
            "back": "/~anime",
        }
        | data,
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
    assert '<input type="hidden" name="back" value="/~anime">' in text


def test_ban_duration_refused_keeps_custom(client: TestClient, holder: Viewer) -> None:
    response = client.post("/mod/bans/SomeOne", data={"duration": "custom", "custom_days": "0"})

    text = _text(response.text)
    assert '<option value="custom" selected>' in text
    assert 'name="custom_days" type="number" min="1" max="3650" value="0"' in text


def test_ban_invalid(client: TestClient, holder: Viewer, ban_service: MagicMock) -> None:
    ban_service.ban.side_effect = BanInvalid(
        make_user(),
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


def test_ban_htmx_redirects(client: TestClient, holder: Viewer) -> None:
    response = client.post("/mod/bans/SomeOne", data={"duration": "7"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/mod/bans/SomeOne"


# unbanning


@pytest.mark.parametrize(
    ("data", "reason"),
    [({"reason": "appeal accepted"}, "appeal accepted"), ({}, "")],
    ids=["reason", "no-reason"],
)
def test_unban(
    client: TestClient, holder: Viewer, ban_service: MagicMock, data: dict[str, str], reason: str
) -> None:
    response = client.post("/mod/bans/SomeOne/unban", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/bans/SomeOne"
    ban_service.unban.assert_awaited_once_with(
        actor=holder, username="SomeOne", reason=reason, origin=ORIGIN
    )


@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (referer("/mod/mail/cv2abc34"), "/mod/mail/cv2abc34"),
        # the bans page's own form
        (referer("/mod/bans/SomeOne"), "/mod/bans/SomeOne"),
        ({"referer": "https://evil.example/mod/mail/cv2abc34"}, "/mod/bans/SomeOne"),
    ],
)
def test_unban_origin(
    client: TestClient, holder: Viewer, headers: dict[str, str], location: str
) -> None:
    response = client.post("/mod/bans/SomeOne/unban", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


def test_unban_back_token_ignored(client: TestClient, holder: Viewer) -> None:
    response = client.post("/mod/bans/SomeOne/unban", data={"back": "mail-cv2abc34"})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/bans/SomeOne"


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


@pytest.mark.parametrize(
    ("params", "source", "back"),
    [
        # these two are returned to even without an item
        ({}, "/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ({}, "/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ({"post": "abc123"}, "/~anime?sort=new&utm=x#top", "/~anime?sort=new"),
        ({"post": "abc123"}, "/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
    ],
)
def test_page_carries_origin(
    client: TestClient, holder: Viewer, params: dict[str, str], source: str, back: str
) -> None:
    response = client.get("/mod/bans/SomeOne", params=params, headers=referer(source))

    assert f'<input type="hidden" name="back" value="{back}">' in _text(response.text)


@pytest.mark.parametrize(
    ("params", "headers"),
    [
        # without an item, the ban returns to the bans page
        ({}, referer("/user/SomeOne")),
        ({}, referer("/mod/log")),
        ({}, referer("/~anime")),
        # a ban from the post page also returns to the bans page
        ({"post": "abc123"}, referer("/~anime/abc123/a_title")),
        ({"post": "abc123"}, {"referer": "http://testserver.evil.example/~anime"}),
        ({"post": "abc123"}, referer("/~anime?sort=junk")),
        ({"post": "abc123"}, {}),
        # `back` in the query is ignored
        ({"post": "abc123", "back": "/~anime"}, {}),
    ],
)
def test_page_without_origin(
    client: TestClient, holder: Viewer, params: dict[str, str], headers: dict[str, str]
) -> None:
    response = client.get("/mod/bans/SomeOne", params=params, headers=headers)

    assert response.status_code == 200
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
def test_ban_back(client: TestClient, holder: Viewer, back: str, location: str) -> None:
    response = client.post(
        "/mod/bans/SomeOne",
        data={"duration": "permanent", "post": "abc123", "back": back},
        # `back` wins over the page the form is on
        headers=referer("/mod/bans/SomeOne"),
    )

    assert response.status_code == 303
    assert response.headers["location"] == location
