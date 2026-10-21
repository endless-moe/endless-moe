from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_auth, get_posting
from endless_moe.main import app
from endless_moe.models import Group, Post, User
from endless_moe.services.auth import AuthService
from endless_moe.services.posting import PostingService
from endless_moe.services.posts import PostNotFound, PostPage
from endless_moe.services.users import UserNotFound


def _profile_user() -> User:
    return User(id=3, username="SomeOne", created_at=datetime(2026, 10, 15, 1, 2, tzinfo=UTC))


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
def client(auth: MagicMock, posting: MagicMock) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_posting] = lambda: posting
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def logged_in(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser")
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

    assert client.get("/user/nobody").status_code == 404
