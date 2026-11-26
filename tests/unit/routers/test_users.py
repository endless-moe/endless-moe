from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.data.users import UserNotFound
from endless_moe.deps import (
    get_auth,
    get_ban_service,
    get_conversation_service,
    get_grant_service,
    get_invite_service,
    get_mod_note_service,
    get_modmail_service,
    get_post_service,
    get_report_service,
)
from endless_moe.errors import NotAllowed
from endless_moe.main import app
from endless_moe.models import Group, Post, User, UserGrant
from endless_moe.models.audit_event import Origin
from endless_moe.models.user_grant import Grant
from endless_moe.services.auth import AuthService
from endless_moe.services.conversations import ConversationService
from endless_moe.services.grants import GrantService
from endless_moe.services.invites import InviteService
from endless_moe.services.mod_notes import ModNoteService, ModNoteSummary
from endless_moe.services.modmail import ModmailService
from endless_moe.services.posts import PostService
from endless_moe.services.reports import ReportService

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")


def _profile_user(*, is_admin: bool = False, grants: tuple[Grant, ...] = ()) -> User:
    user = User(
        id=3,
        username="SomeOne",
        created_at=datetime(2026, 10, 15, 1, 2, tzinfo=UTC),
        is_admin=is_admin,
        invites_available=2,
    )
    set_committed_value(user, "grant_rows", [UserGrant(grant=grant) for grant in grants])
    return user


def _post() -> Post:
    return Post(
        id=1,
        slug="abc123",
        title="Houseki no Kuni season 2 announced",
        tags=[],
        created_at=datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
        group=Group(id=1, path="anime"),
        user=_profile_user(),
    )


@pytest.fixture
def auth() -> MagicMock:
    mock: MagicMock = create_autospec(AuthService, instance=True)
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def post_service() -> MagicMock:
    mock: MagicMock = create_autospec(PostService, instance=True)
    mock.user_page.return_value = (_profile_user(), PostPage([], None))
    return mock


@pytest.fixture
def invite_service() -> MagicMock:
    mock: MagicMock = create_autospec(InviteService, instance=True)
    mock.set_invites_available.return_value = _profile_user()
    mock.invite_target.return_value = _profile_user()
    return mock


@pytest.fixture
def grant_service() -> MagicMock:
    mock: MagicMock = create_autospec(GrantService, instance=True)
    mock.set_grants.return_value = _profile_user()
    return mock


@pytest.fixture
def mod_note_service() -> MagicMock:
    mock: MagicMock = create_autospec(ModNoteService, instance=True)
    mock.summaries.return_value = {}
    return mock


@pytest.fixture
def conversation_service() -> MagicMock:
    mock: MagicMock = create_autospec(ConversationService, instance=True)
    # load_user renders the count in the header; the autospec default is a truthy mock
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def modmail_service() -> MagicMock:
    mock: MagicMock = create_autospec(ModmailService, instance=True)
    # load_user renders the count in the header for holders
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def client(
    auth: MagicMock,
    post_service: MagicMock,
    invite_service: MagicMock,
    grant_service: MagicMock,
    mod_note_service: MagicMock,
    ban_service: MagicMock,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_modmail_service] = lambda: modmail_service
    report_service = create_autospec(ReportService, instance=True)
    # load_user renders the count in the header for holders
    report_service.open_count.return_value = 0
    app.dependency_overrides[get_report_service] = lambda: report_service
    app.dependency_overrides[get_conversation_service] = lambda: conversation_service
    app.dependency_overrides[get_post_service] = lambda: post_service
    app.dependency_overrides[get_invite_service] = lambda: invite_service
    app.dependency_overrides[get_grant_service] = lambda: grant_service
    app.dependency_overrides[get_mod_note_service] = lambda: mod_note_service
    app.dependency_overrides[get_ban_service] = lambda: ban_service
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def logged_in(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser", is_admin=False)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


@pytest.fixture
def admin(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser", is_admin=True)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_user_page_logged_out_not_found(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/user/SomeOne")

    assert response.status_code == 404
    post_service.user_page.assert_not_awaited()


def test_user_page_lists_posts(
    client: TestClient, post_service: MagicMock, logged_in: User
) -> None:
    post = _post()
    post_service.user_page.return_value = (_profile_user(), PostPage([post], None))

    response = client.get("/user/SomeOne")

    assert response.status_code == 200
    assert '<h1 class="heading-main">SomeOne</h1>' in response.text
    assert "<title>SomeOne - endless.moe</title>" in response.text
    assert f'href="{post.url_path}"' in response.text
    post_service.user_page.assert_awaited_once_with("SomeOne", None, logged_in)


def test_user_page_removed_marker(
    client: TestClient, post_service: MagicMock, logged_in: User
) -> None:
    post = _post()
    post.removed_at = datetime(2026, 10, 20, tzinfo=UTC)
    post_service.user_page.return_value = (_profile_user(), PostPage([post], None))

    text = client.get("/user/SomeOne").text

    assert '<span class="removed-label">Removed</span>' in text
    # a removed post's path has no title slug
    assert 'href="/~anime/abc123"' in text


def test_user_page_empty(client: TestClient, logged_in: User) -> None:
    assert "No posts yet." in client.get("/user/SomeOne").text


def test_user_page_send_message_link(client: TestClient, logged_in: User) -> None:
    text = client.get("/user/SomeOne").text

    assert '<a class="user-send-message" href="/messages/to/SomeOne">Send a message</a>' in text


def test_user_page_banned_no_send_message_link(client: TestClient, banned: User) -> None:
    text = client.get("/user/SomeOne").text

    assert "user-send-message" not in text
    assert "ban-notice" in text


def test_user_page_own_no_send_message_link(
    client: TestClient, post_service: MagicMock, logged_in: User
) -> None:
    own = User(id=7, username="MyUser", created_at=datetime(2026, 10, 15, tzinfo=UTC))
    post_service.user_page.return_value = (own, PostPage([], None))

    assert "user-send-message" not in client.get("/user/MyUser").text


def _log_in_holder(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser")
    set_committed_value(user, "grant_rows", [UserGrant(grant=Grant.MODMAIL)])
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


MODMAIL_LINK = '<a class="user-send-message" href="/mod/mail/to/SomeOne">Message as moderators</a>'


def test_user_page_modmail_link_for_holder(client: TestClient, auth: MagicMock) -> None:
    _log_in_holder(client, auth)

    assert MODMAIL_LINK in client.get("/user/SomeOne").text


def test_user_page_modmail_link_absent_on_own_page(
    client: TestClient, auth: MagicMock, post_service: MagicMock
) -> None:
    own = _log_in_holder(client, auth)
    own.created_at = datetime(2026, 10, 15, tzinfo=UTC)
    post_service.user_page.return_value = (own, PostPage([], None))

    assert "Message as moderators" not in client.get("/user/MyUser").text


def test_user_page_modmail_link_absent_for_member(client: TestClient, logged_in: User) -> None:
    assert "Message as moderators" not in client.get("/user/SomeOne").text


def test_user_page_sidebar_join_date(client: TestClient, logged_in: User) -> None:
    text = client.get("/user/SomeOne").text

    assert '<time datetime="2026-10-15T01:02:00+00:00">2026-10-15</time>' in text


def test_user_page_after(client: TestClient, post_service: MagicMock, logged_in: User) -> None:
    client.get("/user/SomeOne?after=xyz789")

    post_service.user_page.assert_awaited_once_with("SomeOne", "xyz789", logged_in)


def test_user_page_next_link(client: TestClient, post_service: MagicMock, logged_in: User) -> None:
    post_service.user_page.return_value = (_profile_user(), PostPage([_post()], "abc123"))

    assert 'href="?after=abc123"' in client.get("/user/SomeOne").text


def test_user_page_redirects_to_canonical_case(client: TestClient, logged_in: User) -> None:
    response = client.get("/user/someone?after=xyz789")

    assert response.status_code == 301
    assert response.headers["location"] == "/user/SomeOne"


@pytest.mark.parametrize("error", [UserNotFound("nobody"), PostNotFound("gone")])
def test_user_page_not_found(
    client: TestClient, post_service: MagicMock, logged_in: User, error: Exception
) -> None:
    post_service.user_page.side_effect = error

    response = client.get("/user/nobody")

    assert response.status_code == 404
    assert "404 Not Found" in response.text


def test_admin_sidebar_shown_to_admin(client: TestClient, admin: User) -> None:
    text = client.get("/user/SomeOne").text

    assert 'class="admin-tools"' in text
    assert 'action="/user/SomeOne/invites"' in text
    assert '<label class="form-label" for="invites_available">Invites available</label>' in text
    assert 'value="2"' in text
    assert "aria-invalid" not in text


def test_admin_sidebar_hidden_from_member(client: TestClient, logged_in: User) -> None:
    text = client.get("/user/SomeOne").text

    assert "admin-tools" not in text
    assert 'name="invites_available"' not in text


def test_admin_sidebar_for_admin_target(
    client: TestClient, post_service: MagicMock, admin: User
) -> None:
    post_service.user_page.return_value = (_profile_user(is_admin=True), PostPage([], None))

    text = client.get("/user/SomeOne").text

    assert "Admin account" in text
    assert 'name="invites_available"' not in text


def test_sidebar_never_shows_inviter(client: TestClient, admin: User) -> None:
    assert "invited" not in client.get("/user/SomeOne").text.lower()


def test_set_invites_redirects(client: TestClient, invite_service: MagicMock, admin: User) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": " 3 "})

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=3, origin=ORIGIN
    )


def test_set_invites_logged_out_not_found(client: TestClient, invite_service: MagicMock) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 404
    invite_service.set_invites_available.assert_not_awaited()


def test_set_invites_not_found(client: TestClient, invite_service: MagicMock, admin: User) -> None:
    invite_service.set_invites_available.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "3"})

    assert response.status_code == 404


@pytest.mark.parametrize("value", ["3", "abc", "1001"])
def test_set_invites_not_admin_forbidden(
    client: TestClient, invite_service: MagicMock, logged_in: User, value: str
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": value})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    invite_service.set_invites_available.assert_not_awaited()


def test_set_invites_admin_target_forbidden(
    client: TestClient, invite_service: MagicMock, admin: User
) -> None:
    invite_service.set_invites_available.side_effect = NotAllowed()

    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("value", ["0", "1000"])
def test_set_invites_bounds_accepted(
    client: TestClient, invite_service: MagicMock, admin: User, value: str
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 303
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=int(value), origin=ORIGIN
    )


@pytest.mark.parametrize("value", ["-1", "1001"])
def test_set_invites_out_of_range_rerenders(
    client: TestClient, post_service: MagicMock, invite_service: MagicMock, admin: User, value: str
) -> None:
    post_service.user_page.return_value = (_profile_user(), PostPage([_post()], None))

    response = client.post("/user/someone/invites", data={"invites_available": f" {value} "})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert f'value="{value}"' in response.text
    assert 'aria-describedby="invites_available-error"' in response.text
    assert "Houseki no Kuni season 2 announced" in response.text
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_awaited_once_with("someone", None, admin)


@pytest.mark.parametrize(
    "value", ["", " abc ", "1.5", pytest.param("1" * 5000, id="past-int-digit-limit")]
)
def test_set_invites_unparseable_rerenders(
    client: TestClient, post_service: MagicMock, invite_service: MagicMock, admin: User, value: str
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert f'value="{value.strip()}"' in response.text
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_awaited_once_with("someone", None, admin)


HTMX = {"HX-Request": "true"}


def test_set_invites_htmx_invalid_returns_section(
    client: TestClient, post_service: MagicMock, invite_service: MagicMock, admin: User
) -> None:
    response = client.post(
        "/user/someone/invites", data={"invites_available": " -1 "}, headers=HTMX
    )

    assert response.status_code == 422
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert "<html" not in response.text
    assert 'value="-1"' in response.text
    assert "Enter a whole number from 0 to 1000." in response.text
    assert 'hx-post="/user/SomeOne/invites" hx-target="#admin-tools"' in response.text
    assert "Saved." not in response.text
    invite_service.invite_target.assert_awaited_once_with("someone")
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_success_shows_saved(
    client: TestClient, post_service: MagicMock, invite_service: MagicMock, admin: User
) -> None:
    target = _profile_user()
    target.invites_available = 5
    invite_service.set_invites_available.return_value = target

    response = client.post("/user/someone/invites", data={"invites_available": "5"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'value="5"' in response.text
    assert '<span class="invites-saved" role="status">Saved.</span>' in response.text
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=5, origin=ORIGIN
    )
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_unknown_user(
    client: TestClient, invite_service: MagicMock, admin: User
) -> None:
    invite_service.invite_target.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "x"}, headers=HTMX)

    assert response.status_code == 404


def test_set_invites_plain_has_no_saved_note(
    client: TestClient, invite_service: MagicMock, admin: User
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": "5"})

    assert response.status_code == 303
    assert "Saved." not in client.get("/user/SomeOne").text


def test_set_invites_htmx_not_admin_forbidden(
    client: TestClient, invite_service: MagicMock, logged_in: User
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"}, headers=HTMX)

    assert response.status_code == 403
    assert "hx-redirect" not in response.headers


def test_set_invites_htmx_logged_out_not_found(
    client: TestClient, invite_service: MagicMock
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"}, headers=HTMX)

    assert response.status_code == 404
    assert "hx-redirect" not in response.headers


def _checkbox(text: str, grant: Grant) -> str:
    """Return the attributes after `value` on `grant`'s checkbox in `text`."""
    marker = f'name="grants" type="checkbox" value="{grant}"'
    start = text.index(marker) + len(marker)
    return text[start : text.index(">", start)]


@pytest.mark.parametrize(
    ("grants", "role"),
    [((Grant.ALL,), "Moderator"), ((Grant.EDIT_TITLE,), "Trusted user")],
)
def test_user_page_role(
    client: TestClient,
    post_service: MagicMock,
    logged_in: User,
    grants: tuple[Grant, ...],
    role: str,
) -> None:
    post_service.user_page.return_value = (_profile_user(grants=grants), PostPage([], None))

    assert f'<dd class="user-role">{role}</dd>' in client.get("/user/SomeOne").text


@pytest.mark.parametrize(("is_admin", "grants"), [(False, ()), (True, (Grant.ALL,))])
def test_user_page_no_role(
    client: TestClient,
    post_service: MagicMock,
    logged_in: User,
    is_admin: bool,
    grants: tuple[Grant, ...],
) -> None:
    post_service.user_page.return_value = (
        _profile_user(is_admin=is_admin, grants=grants),
        PostPage([], None),
    )

    assert "user-role" not in client.get("/user/SomeOne").text


def test_grants_form_shown_to_admin(client: TestClient, admin: User) -> None:
    text = client.get("/user/SomeOne").text

    assert 'action="/user/SomeOne/grants"' in text
    assert '<legend class="form-label">Grants</legend>' in text
    labels = ['for="grant-all">Everything', 'for="grant-post.edit_tags">Edit tags']
    labels.append('for="grant-post.edit_title">Edit title')
    positions = [text.index(label) for label in labels]
    assert positions == sorted(positions)
    for grant in Grant:
        assert _checkbox(text, grant) == ""
    assert "Saved." not in text


def test_grants_form_hidden_from_member(client: TestClient, logged_in: User) -> None:
    assert 'name="grants"' not in client.get("/user/SomeOne").text


def test_grants_form_for_admin_target(
    client: TestClient, post_service: MagicMock, admin: User
) -> None:
    post_service.user_page.return_value = (_profile_user(is_admin=True), PostPage([], None))

    assert 'name="grants"' not in client.get("/user/SomeOne").text


def test_grants_form_one_held(client: TestClient, post_service: MagicMock, admin: User) -> None:
    profile_user = _profile_user(grants=(Grant.EDIT_TAGS,))
    post_service.user_page.return_value = (profile_user, PostPage([], None))

    text = client.get("/user/SomeOne").text

    assert _checkbox(text, Grant.ALL) == ""
    assert _checkbox(text, Grant.EDIT_TAGS) == " checked"
    assert _checkbox(text, Grant.EDIT_TITLE) == ""


def test_grants_form_everything_held(
    client: TestClient, post_service: MagicMock, admin: User
) -> None:
    profile_user = _profile_user(grants=(Grant.ALL,))
    post_service.user_page.return_value = (profile_user, PostPage([], None))

    text = client.get("/user/SomeOne").text

    assert _checkbox(text, Grant.ALL) == " checked"
    assert _checkbox(text, Grant.EDIT_TAGS) == " checked disabled"
    assert _checkbox(text, Grant.EDIT_TITLE) == " checked disabled"


def test_set_grants_redirects(client: TestClient, grant_service: MagicMock, admin: User) -> None:
    response = client.post("/user/someone/grants", data={"grants": ["all", "post.edit_tags"]})

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    grant_service.set_grants.assert_awaited_once_with(
        actor=admin, username="someone", grants={Grant.ALL, Grant.EDIT_TAGS}, origin=ORIGIN
    )


def test_set_grants_none_ticked(client: TestClient, grant_service: MagicMock, admin: User) -> None:
    response = client.post("/user/someone/grants")

    assert response.status_code == 303
    grant_service.set_grants.assert_awaited_once_with(
        actor=admin, username="someone", grants=set(), origin=ORIGIN
    )


def test_set_grants_logged_out_not_found(client: TestClient, grant_service: MagicMock) -> None:
    response = client.post("/user/SomeOne/grants", data={"grants": "all"})

    assert response.status_code == 404
    grant_service.set_grants.assert_not_awaited()


@pytest.mark.parametrize("value", ["all", "nonsense"])
def test_set_grants_not_admin_forbidden(
    client: TestClient, grant_service: MagicMock, logged_in: User, value: str
) -> None:
    response = client.post("/user/SomeOne/grants", data={"grants": value})

    assert response.status_code == 403
    grant_service.set_grants.assert_not_awaited()


def test_set_grants_unknown_value(
    client: TestClient, grant_service: MagicMock, admin: User
) -> None:
    response = client.post("/user/SomeOne/grants", data={"grants": ["all", "post.delete"]})

    assert response.status_code == 422
    grant_service.set_grants.assert_not_awaited()


def test_set_grants_not_found(client: TestClient, grant_service: MagicMock, admin: User) -> None:
    grant_service.set_grants.side_effect = UserNotFound("nobody")

    assert client.post("/user/nobody/grants", data={"grants": "all"}).status_code == 404


def test_set_grants_admin_target_forbidden(
    client: TestClient, grant_service: MagicMock, admin: User
) -> None:
    grant_service.set_grants.side_effect = NotAllowed()

    assert client.post("/user/SomeOne/grants", data={"grants": "all"}).status_code == 403


def test_set_grants_htmx_shows_saved(
    client: TestClient, post_service: MagicMock, grant_service: MagicMock, admin: User
) -> None:
    grant_service.set_grants.return_value = _profile_user(grants=(Grant.ALL,))

    response = client.post("/user/someone/grants", data={"grants": "all"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'hx-post="/user/SomeOne/grants" hx-target="#admin-tools"' in response.text
    assert '<span class="grants-saved" role="status">Saved.</span>' in response.text
    assert "invites-saved" not in response.text
    assert _checkbox(response.text, Grant.ALL) == " checked"
    assert _checkbox(response.text, Grant.EDIT_TAGS) == " checked disabled"
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_keeps_grants(
    client: TestClient, invite_service: MagicMock, admin: User
) -> None:
    invite_service.set_invites_available.return_value = _profile_user(grants=(Grant.EDIT_TITLE,))

    response = client.post("/user/someone/invites", data={"invites_available": "5"}, headers=HTMX)

    assert _checkbox(response.text, Grant.EDIT_TITLE) == " checked"
    assert "grants-saved" not in response.text


def _notes_holder(client: TestClient, auth: MagicMock, *, user_id: int = 7) -> User:
    user = User(id=user_id, username="MyUser")
    set_committed_value(user, "grant_rows", [UserGrant(grant=Grant.USER_MOD_NOTES)])
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_user_page_notes_for_holder(
    client: TestClient, auth: MagicMock, mod_note_service: MagicMock
) -> None:
    holder = _notes_holder(client, auth)
    mod_note_service.summaries.return_value = {
        3: ModNoteSummary(2, "spam_warning", "Spam warning", "links to spam", datetime.now(UTC))
    }

    response = client.get("/user/SomeOne")

    assert '<section class="user-mod-notes">' in response.text
    assert '<span id="mod-note-badge-user" class="mod-note-badge-slot">' in response.text
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/SomeOne"' in response.text
    assert "links to spam" in response.text
    assert '<span class="mod-note-badge-more">+1</span>' in response.text
    history_link = '<a class="mod-note-history-link" href="/mod/notes/SomeOne">Mod note history</a>'
    assert history_link in response.text
    assert '<details class="mod-note-control">' in response.text
    assert 'hx-post="/mod/notes/SomeOne"' in response.text
    assert 'name="post"' not in response.text
    mod_note_service.summaries.assert_awaited_once_with(holder, {3})


def test_user_page_notes_on_own_page(
    client: TestClient, auth: MagicMock, post_service: MagicMock
) -> None:
    _notes_holder(client, auth, user_id=3)

    response = client.get("/user/SomeOne")

    assert '<section class="user-mod-notes">' in response.text
    # no notes: the slot stays as an add's swap target
    assert '<span id="mod-note-badge-user" class="mod-note-badge-slot"></span>' in response.text


def test_user_page_no_notes_for_member(
    client: TestClient, logged_in: User, mod_note_service: MagicMock
) -> None:
    response = client.get("/user/SomeOne")

    for marker in ("user-mod-notes", "mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in response.text
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {3})


def test_set_invites_rerender_has_mod_note_summaries(
    client: TestClient, admin: User, mod_note_service: MagicMock
) -> None:
    client.post("/user/someone/invites", data={"invites_available": "x"})

    mod_note_service.summaries.assert_awaited_once_with(admin, {3})


def _ban_holder(client: TestClient, auth: MagicMock, *grants: Grant) -> User:
    user = User(id=7, username="MyUser")
    set_committed_value(user, "grant_rows", [UserGrant(grant=grant) for grant in grants])
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_user_page_bans_for_holder(
    client: TestClient, auth: MagicMock, ban_service: MagicMock
) -> None:
    holder = _ban_holder(client, auth, Grant.USER_BAN)
    ban_service.markers.return_value = {3}

    text = " ".join(client.get("/user/SomeOne").text.split())

    assert (
        '<section class="user-bans"> <h2>Bans</h2> <span class="ban-marker">banned</span>'
        ' <a class="ban-link" href="/mod/bans/SomeOne">Bans and ban form</a> </section>'
    ) in text
    ban_service.markers.assert_awaited_once_with(holder, {3})


def test_user_page_bans_not_banned(client: TestClient, auth: MagicMock) -> None:
    _ban_holder(client, auth, Grant.USER_BAN)

    text = client.get("/user/SomeOne").text

    assert '<section class="user-bans">' in text
    assert "ban-marker" not in text


@pytest.mark.parametrize("grants", [(), (Grant.USER_MOD_NOTES, Grant.MODMAIL)])
def test_user_page_no_bans_without_grant(
    client: TestClient, auth: MagicMock, ban_service: MagicMock, grants: tuple[Grant, ...]
) -> None:
    viewer = _ban_holder(client, auth, *grants)

    text = client.get("/user/SomeOne").text

    for marker in ("user-bans", "ban-marker", "/mod/bans"):
        assert marker not in text
    ban_service.markers.assert_awaited_once_with(viewer, {3})


def test_set_invites_rerender_has_ban_markers(
    client: TestClient, admin: User, ban_service: MagicMock
) -> None:
    client.post("/user/someone/invites", data={"invites_available": "x"})

    ban_service.markers.assert_awaited_once_with(admin, {3})
