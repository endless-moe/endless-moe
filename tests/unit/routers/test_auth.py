from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from endless_moe.deps import get_session
from endless_moe.main import app
from endless_moe.models import User
from endless_moe.routers import auth
from endless_moe.services.users import PASSWORD_MIN_LENGTH, UsernameTaken

PASSWORD = "mai waifu"


class FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class FakeUsers:
    """
    Stands in for the users service and hashing.

    Names in `taken` (lowercase) fail the pre-check; `error` makes `create_user` raise.
    """

    def __init__(self) -> None:
        self.taken: set[str] = set()
        self.error: Exception | None = None
        self.hashed: list[str] = []
        self.created: list[dict[str, Any]] = []

    async def username_is_taken(self, session: object, username: str) -> bool:
        return username.lower() in self.taken

    async def hash_secret(self, secret: str) -> str:
        self.hashed.append(secret)
        return f"hashed:{secret}"

    async def create_user(self, session: object, *, username: str, password_hash: str) -> User:
        if self.error:
            raise self.error
        self.created.append({"username": username, "password_hash": password_hash})
        return User(username=username, password_hash=password_hash)


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def users(monkeypatch: pytest.MonkeyPatch) -> FakeUsers:
    users = FakeUsers()
    for name in ("username_is_taken", "hash_secret", "create_user"):
        monkeypatch.setattr(auth, name, getattr(users, name))
    return users


@pytest.fixture
def client(session: FakeSession, users: FakeUsers) -> Iterator[TestClient]:
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


def _register(
    client: TestClient,
    username: str = "MyUser",
    password: str = PASSWORD,
    password_confirm: str | None = None,
) -> Response:
    return client.post(
        "/register",
        data={
            "username": username,
            "password": password,
            "password_confirm": password if password_confirm is None else password_confirm,
        },
    )


def test_form_renders(client: TestClient) -> None:
    response = client.get("/register")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    for name in ("username", "password", "password_confirm"):
        assert f'name="{name}"' in response.text
    assert f"at least {PASSWORD_MIN_LENGTH} characters" in response.text
    assert '<aside id="sidebar">' in response.text


def test_register_creates_and_redirects(
    client: TestClient, session: FakeSession, users: FakeUsers
) -> None:
    response = _register(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/register/complete"
    assert users.created == [{"username": "MyUser", "password_hash": f"hashed:{PASSWORD}"}]
    assert session.commits == 1


def test_username_stripped_password_not(client: TestClient, users: FakeUsers) -> None:
    _register(client, username="  MyUser ", password=f" {PASSWORD} ")

    assert users.created == [{"username": "MyUser", "password_hash": f"hashed: {PASSWORD} "}]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"username": "my user"}, "Usernames must be"),
        ({"password": "short", "password_confirm": "short"}, "at least 8 characters"),
        ({"password_confirm": "something else"}, "Passwords don&#39;t match"),
    ],
)
def test_invalid_input_rerenders(
    client: TestClient,
    session: FakeSession,
    users: FakeUsers,
    fields: dict[str, str],
    message: str,
) -> None:
    response = _register(client, **fields)

    assert response.status_code == 422
    assert message in response.text
    assert users.hashed == []
    assert users.created == []
    assert session.commits == 0


def test_rerender_keeps_username_not_password(client: TestClient) -> None:
    response = _register(client, password_confirm="something else")

    assert 'value="MyUser"' in response.text
    assert PASSWORD not in response.text


def test_taken_username_skips_hashing(
    client: TestClient, session: FakeSession, users: FakeUsers
) -> None:
    users.taken.add("myuser")

    response = _register(client)

    assert response.status_code == 422
    assert "The username MyUser is already taken." in response.text
    assert users.hashed == []
    assert users.created == []
    assert session.commits == 0


def test_taken_username_race_rerenders(
    client: TestClient, session: FakeSession, users: FakeUsers
) -> None:
    # pre-check passed, then the unique index refused the insert
    users.error = UsernameTaken("MyUser")

    response = _register(client)

    assert response.status_code == 422
    assert "The username MyUser is already taken." in response.text
    assert session.commits == 0


def test_username_escaped(client: TestClient) -> None:
    response = _register(client, username="<script>x</script>")

    assert response.status_code == 422
    assert "<script>x" not in response.text
    assert "&lt;script&gt;x" in response.text


def test_missing_fields_rerender(client: TestClient) -> None:
    response = client.post("/register", data={})

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")


def test_complete_page(client: TestClient) -> None:
    response = client.get("/register/complete")

    assert response.status_code == 200
    assert "Account created" in response.text
    assert "<aside" not in response.text


def test_home_page(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert 'href="/register"' in response.text


def test_stylesheet_served(client: TestClient) -> None:
    response = client.get("/static/css/main.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


# decomposed accent + fullwidth vs plain: look identical, so must match; both directions so
# each field's normalization is exercised
_UNNORMALIZED = "cafe\u0301 \uff50\uff41\uff53\uff53"
_NORMALIZED = "caf\u00e9 pass"


@pytest.mark.parametrize(
    ("password", "password_confirm"),
    [(_UNNORMALIZED, _NORMALIZED), (_NORMALIZED, _UNNORMALIZED)],
)
def test_password_normalized_before_compare_and_hash(
    client: TestClient, users: FakeUsers, password: str, password_confirm: str
) -> None:
    response = _register(client, password=password, password_confirm=password_confirm)

    assert response.status_code == 303
    assert users.hashed == [_NORMALIZED]


def _post_urlencoded(client: TestClient, body: bytes) -> Response:
    return client.post(
        "/register",
        content=body,
        headers={"content-type": "application/x-www-form-urlencoded"},
    )


def test_file_in_text_field_rejected(client: TestClient, users: FakeUsers) -> None:
    # FastAPI's own validation; JSON for now, an HTML handler comes with error pages
    response = client.post(
        "/register",
        data={"password": PASSWORD, "password_confirm": PASSWORD},
        files={"username": ("a.txt", b"MyUser", "text/plain")},
    )

    assert response.status_code == 422
    assert users.created == []


def test_repeated_field_last_wins(client: TestClient, users: FakeUsers) -> None:
    _post_urlencoded(
        client,
        f"username=first1&username=second2&password={PASSWORD}&password_confirm={PASSWORD}".encode(),
    )

    assert [c["username"] for c in users.created] == ["second2"]


def test_json_body_rerenders_form(client: TestClient, users: FakeUsers) -> None:
    response = client.post(
        "/register",
        json={"username": "MyUser", "password": PASSWORD, "password_confirm": PASSWORD},
    )

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    assert users.created == []


@pytest.mark.parametrize(
    "username", ["My\x00User", "My\u200bUser", "\uff2d\uff59\uff35\uff53\uff45\uff52"]
)
def test_non_ascii_username_rejected(client: TestClient, users: FakeUsers, username: str) -> None:
    response = _register(client, username=username)

    assert response.status_code == 422
    assert users.created == []


def test_unicode_whitespace_stripped_from_username(client: TestClient, users: FakeUsers) -> None:
    _register(client, username="\u3000MyUser\u00a0")

    assert [c["username"] for c in users.created] == ["MyUser"]


def test_control_characters_allowed_in_password(client: TestClient, users: FakeUsers) -> None:
    response = _register(client, password="pass\x00word")

    assert response.status_code == 303
    assert users.hashed == ["pass\x00word"]


def test_invalid_utf8_replaced_in_urlencoded_password(client: TestClient, users: FakeUsers) -> None:
    # pins Starlette's decoding; login must decode the same way to verify
    _post_urlencoded(
        client, b"username=MyUser&password=pass%FF%FEword&password_confirm=pass%FF%FEword"
    )

    assert users.hashed == ["pass\ufffd\ufffdword"]


def test_oversized_field_rejected_by_parser(client: TestClient, users: FakeUsers) -> None:
    big = "a" * (1024 * 1024 + 1)

    response = _register(client, password=big)

    assert response.status_code == 400
    assert users.hashed == []


def test_too_many_fields_rejected_by_parser(client: TestClient, users: FakeUsers) -> None:
    extra = "&".join(f"f{i}=x" for i in range(1000))

    response = _post_urlencoded(
        client, f"username=MyUser&password={PASSWORD}&password_confirm={PASSWORD}&{extra}".encode()
    )

    assert response.status_code == 400
    assert users.hashed == []
