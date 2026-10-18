from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from redis.asyncio import Redis

from endless_moe.config import Settings, get_settings
from endless_moe.deps import get_redis, get_session
from endless_moe.lib.tokens import token_digest
from endless_moe.main import app
from endless_moe.models import User
from endless_moe.routers import auth
from endless_moe.services.sessions import SESSION_TTL, create_session, session_user_id
from endless_moe.services.users import PASSWORD_MIN_LENGTH, UsernameTaken

PASSWORD = "mai waifu"


class FakeSession:
    """Counts commits; `get` finds users in `rows` by id."""

    def __init__(self) -> None:
        self.commits = 0
        self.rows: dict[int, User] = {}

    async def commit(self) -> None:
        self.commits += 1

    async def get(self, model: type[User], user_id: int) -> User | None:
        return self.rows.get(user_id)


class FakeUsers:
    """
    Stands in for the users service and hashing.

    Names in `taken` (lowercase) fail the pre-check; `error` makes `create_user` raise.
    `accounts` maps lowercase usernames to the user and password `authenticate` accepts.
    """

    def __init__(self) -> None:
        self.accounts: dict[str, tuple[User, str]] = {}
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

    async def authenticate(self, session: object, *, username: str, password: str) -> User | None:
        user, expected = self.accounts.get(username.lower(), (None, None))
        return user if password == expected else None


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def users(monkeypatch: pytest.MonkeyPatch) -> FakeUsers:
    users = FakeUsers()
    for name in ("username_is_taken", "hash_secret", "create_user", "authenticate"):
        monkeypatch.setattr(auth, name, getattr(users, name))
    return users


@pytest.fixture
def settings() -> Settings:
    # TestClient talks plain HTTP, which a Secure cookie is never sent over
    return Settings(database_url="", redis_url="", environment="local")


@pytest.fixture
def client(
    session: FakeSession, users: FakeUsers, redis: Redis, settings: Settings
) -> Iterator[TestClient]:
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[get_settings] = lambda: settings
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def account(session: FakeSession, users: FakeUsers) -> User:
    user = User(id=7, username="MyUser", password_hash="x")
    session.rows[user.id] = user
    users.accounts["myuser"] = (user, PASSWORD)
    return user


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


def _login(client: TestClient, username: str = "MyUser", password: str = PASSWORD) -> Response:
    return client.post("/login", data={"username": username, "password": password})


async def _logged_in(client: TestClient, redis: Redis, user: User) -> str:
    token = await create_session(redis, user.id)
    client.cookies.set("session", token)
    return token


def test_login_form_renders(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    for name in ("username", "password"):
        assert f'name="{name}"' in response.text
    assert 'autocomplete="current-password"' in response.text


async def test_login_sets_session_cookie(
    client: TestClient, session: FakeSession, redis: Redis, account: User
) -> None:
    response = _login(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert await session_user_id(redis, response.cookies["session"]) == account.id
    assert await redis.dbsize() == 1
    assert session.commits == 1


def test_login_cookie_attributes(client: TestClient, account: User) -> None:
    cookie = _login(client).headers["set-cookie"].lower()

    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert f"max-age={int(SESSION_TTL.total_seconds())}" in cookie
    assert "secure" not in cookie


def test_login_secure_cookie(client: TestClient, settings: Settings, account: User) -> None:
    settings.environment = "production"

    cookie = _login(client).headers["set-cookie"]

    assert cookie.startswith("__Host-session=")
    assert "Secure" in cookie


async def test_session_expiry_matches_cookie(
    client: TestClient, redis: Redis, account: User
) -> None:
    token = _login(client).cookies["session"]

    assert await redis.ttl(f"session:{token_digest(token)}") == SESSION_TTL.total_seconds()


def test_login_username_stripped_case_folded(client: TestClient, account: User) -> None:
    response = _login(client, username="  myuser ")

    assert response.status_code == 303


@pytest.mark.parametrize(
    ("username", "password"), [("MyUser", "wrong password"), ("nobody", PASSWORD), ("", "")]
)
async def test_login_failure_rerenders(
    client: TestClient,
    session: FakeSession,
    redis: Redis,
    account: User,
    username: str,
    password: str,
) -> None:
    response = _login(client, username=username, password=password)

    assert response.status_code == 422
    assert auth.LOGIN_FAILED in response.text
    assert "set-cookie" not in response.headers
    assert await redis.dbsize() == 0
    assert session.commits == 0


def test_login_failure_keeps_username_not_password(client: TestClient, account: User) -> None:
    response = _login(client, password="wrong password")

    assert 'value="MyUser"' in response.text
    assert "wrong password" not in response.text


async def test_login_replaces_existing_session(
    client: TestClient, redis: Redis, account: User
) -> None:
    old = await _logged_in(client, redis, account)

    new = _login(client).cookies["session"]

    assert new != old
    assert await session_user_id(redis, old) is None
    assert await redis.dbsize() == 1


async def test_logout_ends_session(client: TestClient, redis: Redis, account: User) -> None:
    await _logged_in(client, redis, account)

    response = client.post("/logout")

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert await redis.dbsize() == 0
    assert 'session=""' in response.headers["set-cookie"]
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert response.headers["clear-site-data"] == '"cache"'


def test_logout_without_session(client: TestClient) -> None:
    assert client.post("/logout").status_code == 303


def test_logout_get_not_allowed(client: TestClient) -> None:
    assert client.get("/logout").status_code == 405


async def test_logged_in_sidebar(client: TestClient, redis: Redis, account: User) -> None:
    await _logged_in(client, redis, account)

    response = client.get("/")

    assert '<span class="logged-in-user-username">MyUser</span>' in response.text
    assert 'action="/logout"' in response.text
    assert 'href="/register"' not in response.text
    assert 'href="/login"' not in response.text


async def test_logged_in_page_private(client: TestClient, redis: Redis, account: User) -> None:
    await _logged_in(client, redis, account)

    assert client.get("/").headers["cache-control"] == "private, no-store"


def test_logged_out_page_cache_unset(client: TestClient) -> None:
    assert "cache-control" not in client.get("/").headers


def test_logged_out_header(client: TestClient) -> None:
    response = client.get("/")

    assert "logged-in-user" not in response.text
    assert 'href="/login"' in response.text
    assert "<aside" not in response.text


async def test_logged_in_redirected_from_forms(
    client: TestClient, redis: Redis, account: User
) -> None:
    await _logged_in(client, redis, account)

    for path in ("/login", "/register"):
        response = client.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/"


async def test_deleted_user_logged_out(
    client: TestClient, session: FakeSession, redis: Redis, account: User
) -> None:
    await _logged_in(client, redis, account)
    session.rows.clear()

    response = client.get("/login")

    assert response.status_code == 200


def test_unknown_token_logged_out(client: TestClient) -> None:
    client.cookies.set("session", "not-a-real-token")

    assert client.get("/login").status_code == 200


async def test_sidebar_username_escaped(
    client: TestClient, session: FakeSession, redis: Redis
) -> None:
    user = User(id=8, username="<b>x</b>", password_hash="x")
    session.rows[user.id] = user
    await _logged_in(client, redis, user)

    response = client.get("/")

    assert "<b>x</b>" not in response.text
    assert "&lt;b&gt;x&lt;/b&gt;" in response.text
