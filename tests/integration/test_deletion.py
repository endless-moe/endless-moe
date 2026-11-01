import os
import secrets
from collections.abc import Callable, Iterator
from typing import NamedTuple

import httpx2
import pytest

# as in conftest
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")


class Member(NamedTuple):
    client: httpx2.Client
    username: str
    password: str


@pytest.fixture
def register(new_invite_code: Callable[[], str]) -> Iterator[Callable[[], Member]]:
    """Yield a function that registers a new user and returns a client logged in as them."""
    clients: list[httpx2.Client] = []

    def build() -> Member:
        username = f"it-{secrets.token_hex(4)}"
        # random per user: the account outlives the run, and may be on a deployed stack
        password = secrets.token_urlsafe(18)
        data = {
            "invite_code": new_invite_code(),
            "username": username,
            "password": password,
            "password_confirm": password,
        }
        client = httpx2.Client(base_url=BASE_URL)
        clients.append(client)
        assert client.post("/register", data=data).status_code == 303
        login = client.post("/login", data={"username": username, "password": password})
        assert login.status_code == 303
        return Member(client, username, password)

    yield build
    for client in clients:
        client.close()


def _new_post(client: httpx2.Client, title: str) -> str:
    """Submit a text post to ~anime and return its path."""
    response = client.post("/submit", data={"group": "anime", "title": title, "text": "Hi"})
    assert response.status_code == 303
    return response.headers["location"]


def _comment(client: httpx2.Client, post_path: str, text: str, parent: str = "") -> str:
    """Comment on the post at `post_path` and return the comment's slug."""
    # /~group/slug/title_slug
    _, group, slug, _ = post_path.split("/")
    response = client.post(
        f"/{group}/{slug}/comments", data={"text": text, "tags": "", "parent": parent}
    )
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _section(html: str) -> str:
    start = html.index('<section class="comments"')
    return html[start : html.index("</section>", start)]


def _delete_comment(client: httpx2.Client, post_path: str, slug: str) -> None:
    response = client.post(f"{_slugless(post_path)}/comments/{slug}/delete")
    assert response.status_code == 303
    assert response.headers["location"] == f"{post_path}#comment-{slug}"


def test_delete_comment_with_reply(register: Callable[[], Member], client: httpx2.Client) -> None:
    author, replier = register().client, register().client
    post_path = _new_post(author, f"Deletion post {secrets.token_hex(4)}")
    secret = f"secret {secrets.token_hex(4)}"
    parent = _comment(author, post_path, secret)
    _comment(replier, post_path, "the reply", parent)

    _delete_comment(author, post_path, parent)
    # a second delete is a no-op with the same redirect
    _delete_comment(author, post_path, parent)

    section = _section(client.get(post_path).text)
    assert '<span class="comment-author">[deleted]</span>' in section
    assert "the reply" in section
    assert secret not in section
    assert '<h2 data-comment-count="1">1 comment</h2>' in section


def test_delete_comment_not_author(register: Callable[[], Member]) -> None:
    author, other = register().client, register().client
    post_path = _new_post(author, f"Deletion post {secrets.token_hex(4)}")
    slug = _comment(author, post_path, "mine")

    assert other.post(f"{_slugless(post_path)}/comments/{slug}/delete").status_code == 403


def test_admin_sees_deleted_comment(
    register: Callable[[], Member], admin_client: httpx2.Client
) -> None:
    author = register().client
    post_path = _new_post(author, f"Deletion post {secrets.token_hex(4)}")
    secret = f"secret {secrets.token_hex(4)}"
    slug = _comment(author, post_path, secret)
    _delete_comment(author, post_path, slug)

    section = _section(admin_client.get(post_path).text)
    assert secret in section
    assert "deleted-visible" in section


def test_delete_comment_on_deleted_post(
    register: Callable[[], Member], client: httpx2.Client
) -> None:
    author, commenter = register().client, register().client
    post_path = _new_post(author, f"Deletion post {secrets.token_hex(4)}")
    secret = f"secret {secrets.token_hex(4)}"
    slug = _comment(commenter, post_path, secret)
    assert author.post(f"{_slugless(post_path)}/delete").status_code == 303
    assert secret in _section(client.get(_slugless(post_path)).text)

    # a deleted post's path is slugless
    response = commenter.post(f"{_slugless(post_path)}/comments/{slug}/delete")
    assert response.status_code == 303
    assert response.headers["location"] == f"{_slugless(post_path)}#comment-{slug}"

    assert secret not in _section(client.get(_slugless(post_path)).text)


def test_delete_post_leaves_listing(register: Callable[[], Member], client: httpx2.Client) -> None:
    author = register().client
    title = f"Deleted post {secrets.token_hex(4)}"
    post_path = _new_post(author, title)
    _comment(author, post_path, "still here")
    assert title in client.get("/").text

    response = author.post(f"{_slugless(post_path)}/delete")
    assert response.status_code == 303
    assert response.headers["location"] == _slugless(post_path)

    assert title not in client.get("/").text
    page = client.get(_slugless(post_path))
    assert page.status_code == 200
    assert title not in page.text
    assert "still here" in page.text
    # the old titled URL redirects to the slugless one
    assert client.get(post_path).headers["location"] == _slugless(post_path)


@pytest.mark.parametrize("username", ["Endless_Moe", "ADMIN"])
def test_register_reserved_username(
    client: httpx2.Client, new_invite_code: Callable[[], str], username: str
) -> None:
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": "a long password",
        "password_confirm": "a long password",
    }

    response = client.post("/register", data=data)

    assert response.status_code == 422
    assert f"The username {username} is already taken." in response.text


def _delete_account(member: Member, *, delete_content: bool) -> None:
    data = {
        "password": member.password,
        "username": member.username.upper(),
        "content": "delete" if delete_content else "keep",
    }
    response = member.client.post("/settings/delete-account", data=data)
    assert response.status_code == 303
    assert response.headers["location"] == "/account-deleted"


def _log_in(username: str, password: str) -> httpx2.Response:
    with httpx2.Client(base_url=BASE_URL) as client:
        return client.post("/login", data={"username": username, "password": password})


def test_delete_account_keeps_content(
    register: Callable[[], Member], client: httpx2.Client, admin_client: httpx2.Client
) -> None:
    member = register()
    title = f"Kept post {secrets.token_hex(4)}"
    _new_post(member.client, title)

    _delete_account(member, delete_content=False)

    front = client.get("/").text
    assert title in front
    assert member.username not in front
    assert '<span class="post-author">[deleted]</span>' in front
    assert admin_client.get(f"/user/{member.username}").status_code == 404
    assert _log_in(member.username, member.password).status_code == 422


def test_delete_account_logs_out_other_client(register: Callable[[], Member]) -> None:
    member = register()
    with httpx2.Client(base_url=BASE_URL) as other:
        login = other.post(
            "/login", data={"username": member.username, "password": member.password}
        )
        assert login.status_code == 303
        assert other.get("/settings").status_code == 200

        _delete_account(member, delete_content=False)

        response = other.get("/settings")
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
    # the deleting client's own session ended too
    assert member.client.get("/settings").status_code == 303


def test_delete_account_all_content(register: Callable[[], Member], client: httpx2.Client) -> None:
    member = register()
    title = f"Gone post {secrets.token_hex(4)}"
    _new_post(member.client, title)

    _delete_account(member, delete_content=True)

    assert title not in client.get("/").text


def test_delete_account_wrong_password(register: Callable[[], Member]) -> None:
    member = register()
    data = {"password": "wrong password", "username": member.username, "content": "keep"}

    response = member.client.post("/settings/delete-account", data=data)

    assert response.status_code == 422
    assert "Wrong password." in response.text
    assert member.client.get("/settings").status_code == 200


def test_deleted_username_not_registrable(
    register: Callable[[], Member], client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    member = register()
    _delete_account(member, delete_content=False)
    username = member.username.upper()
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": "a long password",
        "password_confirm": "a long password",
    }

    response = client.post("/register", data=data)

    assert response.status_code == 422
    assert f"The username {username} is already taken." in response.text
