from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_auth, get_posting
from endless_moe.main import app
from endless_moe.models import Group, Post, User
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.services.auth import AuthService
from endless_moe.services.groups import GroupNotFound
from endless_moe.services.posting import PostingService, SubmissionInvalid
from endless_moe.services.posts import PostNotFound, PostPage
from endless_moe.services.rate_limits import RateLimited


def _group() -> Group:
    return Group(id=1, path="anime", short_description="Japanese animation")


def _post(
    *,
    slug: str = "abc123",
    title: str = "Frieren season 2 announced",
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
        group=_group(),
        user=User(id=7, username="MyUser"),
    )


@pytest.fixture
def auth() -> MagicMock:
    mock: MagicMock = create_autospec(AuthService, instance=True)
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def posting() -> MagicMock:
    mock: MagicMock = create_autospec(PostingService, instance=True)
    mock.front_page.return_value = PostPage([], None)
    mock.group_page.return_value = (_group(), PostPage([], None))
    mock.post.return_value = None
    mock.groups.return_value = []
    mock.rendered_text.return_value = None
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


def test_front_page_empty(client: TestClient, posting: MagicMock) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "No posts yet." in response.text
    posting.front_page.assert_awaited_once_with(None)


def test_front_page_link_post(client: TestClient, posting: MagicMock) -> None:
    post = _post(link="https://www.example.com/news", tags=["spoilers.frieren", "season 2"])
    posting.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert '<a href="https://www.example.com/news" rel="nofollow ugc">' in text
    assert "(example.com)" in text
    assert f'href="{post.url_path}"' in text
    assert '<a href="/~anime">~anime</a>' in text
    assert "<li>spoilers.frieren</li>" in text
    assert "<li>season 2</li>" in text
    assert "MyUser" in text
    assert 'datetime="2026-10-18T12:00:00+00:00"' in text


def test_front_page_text_post_links_to_post(client: TestClient, posting: MagicMock) -> None:
    post = _post()
    posting.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert f'<a href="{post.url_path}">Frieren season 2 announced</a>' in text
    assert "nofollow" not in text


def test_front_page_after(client: TestClient, posting: MagicMock) -> None:
    client.get("/?after=xyz789")

    posting.front_page.assert_awaited_once_with("xyz789")


def test_next_page_link(client: TestClient, posting: MagicMock) -> None:
    posting.front_page.return_value = PostPage([_post()], "abc123")

    assert 'href="?after=abc123"' in client.get("/").text


def test_no_next_link_on_last_page(client: TestClient, posting: MagicMock) -> None:
    posting.front_page.return_value = PostPage([_post()], None)

    assert "?after=" not in client.get("/").text


def test_unknown_after_not_found(client: TestClient, posting: MagicMock) -> None:
    posting.front_page.side_effect = PostNotFound("gone")

    response = client.get("/?after=gone")

    assert response.status_code == 404
    assert "404 Not Found" in response.text


def test_title_escaped(client: TestClient, posting: MagicMock) -> None:
    posting.front_page.return_value = PostPage([_post(title="<script>x</script>")], None)

    text = client.get("/").text

    assert "<script>x</script>" not in text
    assert "&lt;script&gt;x&lt;/script&gt;" in text


def test_group_page(client: TestClient, posting: MagicMock) -> None:
    response = client.get("/~anime")

    assert response.status_code == 200
    assert '<h1 class="heading-main">~anime</h1>' in response.text
    assert "<title>~anime - endless.moe</title>" in response.text
    assert "Japanese animation" in response.text
    posting.group_page.assert_awaited_once_with("anime", None)


def test_group_page_after(client: TestClient, posting: MagicMock) -> None:
    client.get("/~anime?after=xyz789")

    posting.group_page.assert_awaited_once_with("anime", "xyz789")


def test_group_page_redirects_to_canonical_case(client: TestClient) -> None:
    response = client.get("/~Anime")

    assert response.status_code == 301
    assert response.headers["location"] == "/~anime"


@pytest.mark.parametrize("error", [GroupNotFound("nope"), PostNotFound("gone")])
def test_group_page_not_found(client: TestClient, posting: MagicMock, error: Exception) -> None:
    posting.group_page.side_effect = error

    assert client.get("/~nope").status_code == 404


def test_post_page(client: TestClient, posting: MagicMock) -> None:
    post = _post(link="https://example.com/news", text="x")
    posting.post.return_value = post
    posting.rendered_text.return_value = "<p>rendered</p>"

    response = client.get(post.url_path)

    assert response.status_code == 200
    assert '<h1 class="heading-main">Frieren season 2 announced</h1>' in response.text
    assert "<title>Frieren season 2 announced - endless.moe</title>" in response.text
    assert '<a href="https://example.com/news" rel="nofollow ugc">' in response.text
    assert '<div class="post-text"><p>rendered</p></div>' in response.text
    posting.post.assert_awaited_once_with("abc123")
    posting.rendered_text.assert_awaited_once_with(post)


def test_pages_load_spoiler_script(client: TestClient, posting: MagicMock) -> None:
    post = _post(text="||x||")
    posting.post.return_value = post

    # url_for gives an absolute URL
    script = '<script src="http://testserver/static/js/spoilers.js" defer></script>'
    assert script in client.get(post.url_path).text


def test_spoiler_script_served(client: TestClient) -> None:
    response = client.get("/static/js/spoilers.js")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_post_page_without_text(client: TestClient, posting: MagicMock) -> None:
    post = _post()
    posting.post.return_value = post

    assert "post-text" not in client.get(post.url_path).text


@pytest.mark.parametrize(
    "path",
    [
        "/~anime/abc123",
        "/~anime/abc123/old_title",
        "/~games/abc123/frieren_season_2_announced",
        "/~ANIME/ABC123/frieren_season_2_announced",
    ],
)
def test_post_page_redirects_to_canonical(
    client: TestClient, posting: MagicMock, path: str
) -> None:
    posting.post.return_value = _post()

    response = client.get(path)

    assert response.status_code == 301
    assert response.headers["location"] == "/~anime/abc123/frieren_season_2_announced"


def test_post_page_without_title_slug(client: TestClient, posting: MagicMock) -> None:
    posting.post.return_value = _post(title="?!")

    assert client.get("/~anime/abc123").status_code == 200
    assert client.get("/~anime/abc123/x").headers["location"] == "/~anime/abc123"


def test_non_ascii_title_redirect_followable(client: TestClient, posting: MagicMock) -> None:
    posting.post.return_value = _post(title="呪術廻戦")

    location = client.get("/~anime/abc123").headers["location"]

    assert location == "/~anime/abc123/" + quote("呪術廻戦")
    assert client.get(location).status_code == 200


def test_post_page_not_found(client: TestClient) -> None:
    assert client.get("/~anime/nope").status_code == 404


def test_sidebar_submit_link(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    post = _post()
    posting.post.return_value = post

    assert 'href="/submit"' in client.get("/").text
    assert 'href="/submit?group=anime"' in client.get("/~anime").text
    assert 'href="/submit?group=anime"' in client.get(post.url_path).text


def test_author_linked_logged_in(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    posting.front_page.return_value = PostPage([_post()], None)

    assert '<a class="post-author" href="/user/MyUser">MyUser</a>' in client.get("/").text


def test_author_not_linked_logged_out(client: TestClient, posting: MagicMock) -> None:
    posting.front_page.return_value = PostPage([_post()], None)

    text = client.get("/").text

    assert '<span class="post-author">MyUser</span>' in text
    assert "/user/" not in text


def test_sidebar_username_links_to_user_page(client: TestClient, logged_in: User) -> None:
    text = client.get("/").text

    assert '<a class="logged-in-user-username" href="/user/MyUser">MyUser</a>' in text


def test_sidebar_settings_link(client: TestClient, logged_in: User) -> None:
    assert (
        '<a class="logged-in-user-settings" href="/settings">Settings</a>' in client.get("/").text
    )


def test_no_sidebar_logged_out(client: TestClient) -> None:
    assert "<aside" not in client.get("/").text


FIELDS = {
    "group": "anime",
    "title": "Frieren season 2 announced",
    "link": "example.com",
    "text": "Body",
    "tags": "spoilers\r\nfrieren",
}


def test_submit_form_requires_login(client: TestClient, posting: MagicMock) -> None:
    response = client.get("/submit")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    posting.groups.assert_not_awaited()


def test_submit_form_renders(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    posting.groups.return_value = [_group(), Group(id=2, path="games")]

    response = client.get("/submit?group=Anime")

    assert response.status_code == 200
    for name in ("group", "title", "link", "text", "tags"):
        assert f'name="{name}"' in response.text
    assert '<option value="anime" selected>~anime</option>' in response.text
    assert '<option value="games">~games</option>' in response.text
    assert f'maxlength="{TITLE_MAX_LENGTH}"' in response.text


def test_submit_redirects_to_post(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    post = _post()
    posting.submit.return_value = post

    response = client.post("/submit", data=FIELDS)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    # normalization is the service's job
    posting.submit.assert_awaited_once_with(
        user=logged_in,
        group_path="anime",
        title="Frieren season 2 announced",
        link="example.com",
        text="Body",
        tags="spoilers\r\nfrieren",
    )


def test_submit_non_ascii_title_redirect(
    client: TestClient, posting: MagicMock, logged_in: User
) -> None:
    posting.submit.return_value = _post(title="呪術廻戦")

    response = client.post("/submit", data=FIELDS)

    assert response.headers["location"] == "/~anime/abc123/" + quote("呪術廻戦")


def test_submit_missing_fields_reach_service(
    client: TestClient, posting: MagicMock, logged_in: User
) -> None:
    posting.submit.side_effect = SubmissionInvalid({}, {"group": "Choose a group to post in."})

    response = client.post("/submit", data={"title": "Only a title"})

    assert response.status_code == 422
    posting.submit.assert_awaited_once_with(
        user=logged_in, group_path="", title="Only a title", link="", text="", tags=""
    )


def test_submit_logged_out_redirects_to_login(client: TestClient, posting: MagicMock) -> None:
    # login session ended between loading the form and posting it
    response = client.post("/submit", data=FIELDS)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    posting.submit.assert_not_awaited()


def test_submit_refused_rerenders(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    posting.groups.return_value = [_group()]
    posting.submit.side_effect = SubmissionInvalid(
        {
            "group": "anime",
            "title": "",
            "link": "https://javascript:alert(1)",
            "text": "<b>body</b>",
            "tags": "spoilers\nfrieren",
        },
        {"title": "Titles can't be blank.", "link": "Links must be valid URLs."},
    )

    response = client.post("/submit", data=FIELDS)

    assert response.status_code == 422
    assert "Titles can&#39;t be blank." in response.text
    assert "Links must be valid URLs." in response.text
    assert 'aria-invalid="true" aria-describedby="title-error"' in response.text
    assert 'value="https://javascript:alert(1)"' in response.text
    assert "&lt;b&gt;body&lt;/b&gt;</textarea>" in response.text
    assert "spoilers\nfrieren</textarea>" in response.text
    assert '<option value="anime" selected>~anime</option>' in response.text


def test_submit_rate_limited(client: TestClient, posting: MagicMock, logged_in: User) -> None:
    posting.submit.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post("/submit", data=FIELDS)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1200"
    assert "Too many attempts. Try again in 20 minutes." in response.text
    assert 'value="Frieren season 2 announced"' in response.text
