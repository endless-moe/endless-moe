from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_auth, get_commenting, get_posting
from endless_moe.main import app
from endless_moe.models import Group, Post, User
from endless_moe.services.auth import AuthService
from endless_moe.services.commenting import CommentingService, Thread
from endless_moe.services.posting import PostingService
from endless_moe.services.posts import PostPage


@pytest.fixture
def make_post() -> Callable[..., Post]:
    """Return a builder for a post in ~anime by MyUser, with group and user loaded."""

    def build(
        *,
        slug: str = "abc123",
        title: str = "NGNL season 2 announced",
        link: str | None = None,
        text: str | None = None,
        tags: list[str] | None = None,
    ) -> Post:
        return Post(
            id=1,
            slug=slug,
            title=title,
            link=link,
            text=text,
            tags=tags or [],
            created_at=datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
            group=Group(id=1, path="anime", short_description="Japanese animation"),
            user=User(id=7, username="MyUser"),
        )

    return build


@pytest.fixture
def auth() -> MagicMock:
    mock: MagicMock = create_autospec(AuthService, instance=True)
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def posting() -> MagicMock:
    mock: MagicMock = create_autospec(PostingService, instance=True)
    mock.front_page.return_value = PostPage([], None)
    mock.group_page.return_value = (
        Group(id=1, path="anime", short_description="Japanese animation"),
        PostPage([], None),
    )
    mock.post.return_value = None
    mock.groups.return_value = []
    return mock


@pytest.fixture
def commenting() -> MagicMock:
    mock: MagicMock = create_autospec(CommentingService, instance=True)
    mock.thread.return_value = Thread(None, [], 0)
    return mock


@pytest.fixture
def client(auth: MagicMock, posting: MagicMock, commenting: MagicMock) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_posting] = lambda: posting
    app.dependency_overrides[get_commenting] = lambda: commenting
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def logged_in(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser")
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user
