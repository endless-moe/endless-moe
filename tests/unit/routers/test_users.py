from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_auth, get_inviting, get_posting
from endless_moe.errors import NotAllowed
from endless_moe.main import app
from endless_moe.models import Group, Post, User
from endless_moe.services.auth import AuthService
from endless_moe.services.inviting import InvitingService
from endless_moe.services.posting import PostingService
from endless_moe.services.posts import PostNotFound, PostPage
from endless_moe.services.users import UserNotFound


def _profile_user(*, is_admin: bool = False) -> User:
    return User(
        id=3,
        username="SomeOne",
        created_at=datetime(2026, 10, 15, 1, 2, tzinfo=UTC),
        is_admin=is_admin,
        invites_available=2,
    )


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
def posting() -> MagicMock:
    mock: MagicMock = create_autospec(PostingService, instance=True)
    mock.user_page.return_value = (_profile_user(), PostPage([], None))
    return mock


@pytest.fixture
def inviting() -> MagicMock:
    mock: MagicMock = create_autospec(InvitingService, instance=True)
    mock.set_invites_available.return_value = _profile_user()
    mock.invite_target.return_value = _profile_user()
    return mock


@pytest.fixture
def client(auth: MagicMock, posting: MagicMock, inviting: MagicMock) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_posting] = lambda: posting
    app.dependency_overrides[get_inviting] = lambda: inviting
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


def test_user_page_logged_out_not_found(client: TestClient, posting: MagicMock) -> None:
    response = client.get("/user/SomeOne")

    assert response.status_code == 404
    posting.user_page.assert_not_awaited()


def test_user_page_lists_posts(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    post = _post()
    posting.user_page.return_value = (_profile_user(), PostPage([post], None))

    response = client.get("/user/SomeOne")

    assert response.status_code == 200
    assert '<h1 class="heading-main">SomeOne</h1>' in response.text
    assert "<title>SomeOne - endless.moe</title>" in response.text
    assert f'href="{post.url_path}"' in response.text
    posting.user_page.assert_awaited_once_with("SomeOne", None)


def test_user_page_empty(client: TestClient, logged_in: User) -> None:
    assert "No posts yet." in client.get("/user/SomeOne").text


def test_user_page_sidebar_join_date(client: TestClient, logged_in: User) -> None:
    text = client.get("/user/SomeOne").text

    assert '<time datetime="2026-10-15T01:02:00+00:00">2026-10-15</time>' in text


def test_user_page_after(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    client.get("/user/SomeOne?after=xyz789")

    posting.user_page.assert_awaited_once_with("SomeOne", "xyz789")


def test_user_page_next_link(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    posting.user_page.return_value = (_profile_user(), PostPage([_post()], "abc123"))

    assert 'href="?after=abc123"' in client.get("/user/SomeOne").text


def test_user_page_redirects_to_canonical_case(client: TestClient, logged_in: User) -> None:
    response = client.get("/user/someone?after=xyz789")

    assert response.status_code == 301
    assert response.headers["location"] == "/user/SomeOne"


@pytest.mark.parametrize("error", [UserNotFound("nobody"), PostNotFound("gone")])
def test_user_page_not_found(
    client: TestClient, posting: MagicMock, logged_in: User, error: Exception
) -> None:
    posting.user_page.side_effect = error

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
    client: TestClient, posting: MagicMock, admin: User
) -> None:
    posting.user_page.return_value = (_profile_user(is_admin=True), PostPage([], None))

    text = client.get("/user/SomeOne").text

    assert "Admin account" in text
    assert 'name="invites_available"' not in text


def test_sidebar_never_shows_inviter(client: TestClient, admin: User) -> None:
    assert "invited" not in client.get("/user/SomeOne").text.lower()


def test_set_invites_redirects(client: TestClient, inviting: MagicMock, admin: User) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": " 3 "})

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    inviting.set_invites_available.assert_awaited_once_with(username="someone", value=3)


def test_set_invites_logged_out_not_found(client: TestClient, inviting: MagicMock) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 404
    inviting.set_invites_available.assert_not_awaited()


def test_set_invites_not_found(client: TestClient, inviting: MagicMock, admin: User) -> None:
    inviting.set_invites_available.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "3"})

    assert response.status_code == 404


@pytest.mark.parametrize("value", ["3", "abc", "1001"])
def test_set_invites_not_admin_forbidden(
    client: TestClient, inviting: MagicMock, logged_in: User, value: str
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": value})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    inviting.set_invites_available.assert_not_awaited()


def test_set_invites_admin_target_forbidden(
    client: TestClient, inviting: MagicMock, admin: User
) -> None:
    inviting.set_invites_available.side_effect = NotAllowed()

    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("value", ["0", "1000"])
def test_set_invites_bounds_accepted(
    client: TestClient, inviting: MagicMock, admin: User, value: str
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 303
    inviting.set_invites_available.assert_awaited_once_with(username="someone", value=int(value))


@pytest.mark.parametrize("value", ["-1", "1001"])
def test_set_invites_out_of_range_rerenders(
    client: TestClient, posting: MagicMock, inviting: MagicMock, admin: User, value: str
) -> None:
    posting.user_page.return_value = (_profile_user(), PostPage([_post()], None))

    response = client.post("/user/someone/invites", data={"invites_available": f" {value} "})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert f'value="{value}"' in response.text
    assert 'aria-describedby="invites_available-error"' in response.text
    assert "Houseki no Kuni season 2 announced" in response.text
    inviting.set_invites_available.assert_not_awaited()
    posting.user_page.assert_awaited_once_with("someone", None)


@pytest.mark.parametrize(
    "value", ["", " abc ", "1.5", pytest.param("1" * 5000, id="past-int-digit-limit")]
)
def test_set_invites_unparseable_rerenders(
    client: TestClient, posting: MagicMock, inviting: MagicMock, admin: User, value: str
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert f'value="{value.strip()}"' in response.text
    inviting.set_invites_available.assert_not_awaited()
    posting.user_page.assert_awaited_once_with("someone", None)


HTMX = {"HX-Request": "true"}


def test_set_invites_htmx_invalid_returns_section(
    client: TestClient, posting: MagicMock, inviting: MagicMock, admin: User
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
    inviting.invite_target.assert_awaited_once_with("someone")
    inviting.set_invites_available.assert_not_awaited()
    posting.user_page.assert_not_awaited()


def test_set_invites_htmx_success_shows_saved(
    client: TestClient, posting: MagicMock, inviting: MagicMock, admin: User
) -> None:
    target = _profile_user()
    target.invites_available = 5
    inviting.set_invites_available.return_value = target

    response = client.post("/user/someone/invites", data={"invites_available": "5"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'value="5"' in response.text
    assert '<span class="invites-saved" role="status">Saved.</span>' in response.text
    inviting.set_invites_available.assert_awaited_once_with(username="someone", value=5)
    posting.user_page.assert_not_awaited()


def test_set_invites_htmx_unknown_user(
    client: TestClient, inviting: MagicMock, admin: User
) -> None:
    inviting.invite_target.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "x"}, headers=HTMX)

    assert response.status_code == 404


def test_set_invites_plain_has_no_saved_note(
    client: TestClient, inviting: MagicMock, admin: User
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": "5"})

    assert response.status_code == 303
    assert "Saved." not in client.get("/user/SomeOne").text


def test_set_invites_htmx_not_admin_forbidden(
    client: TestClient, inviting: MagicMock, logged_in: User
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"}, headers=HTMX)

    assert response.status_code == 403
    assert "hx-redirect" not in response.headers


def test_set_invites_htmx_logged_out_not_found(client: TestClient, inviting: MagicMock) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"}, headers=HTMX)

    assert response.status_code == 404
    assert "hx-redirect" not in response.headers
