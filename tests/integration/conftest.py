import os
import re
import secrets
import shlex
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx2
import pytest

# black box: talks to a running stack over HTTP, never imports the app
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
# runs the admin CLI inside the stack; override to point at another deployment
ADMIN_CLI = shlex.split(
    os.environ.get("ADMIN_CLI", "docker compose exec -T api python -m endless_moe.cli")
)
# prints the stack's ConsoleMailer output; override to point at another deployment
MAIL_LOG = shlex.split(
    os.environ.get("MAIL_LOG", "docker compose logs api --no-log-prefix --since 10m")
)

_INVITE_CODE = re.compile(r'class="invite-code">([^<]+)<')


@pytest.fixture(scope="session")
def admin_username() -> str:
    return f"it-admin-{secrets.token_hex(4)}"


@pytest.fixture(scope="session")
def admin_client(admin_username: str) -> Iterator[httpx2.Client]:
    """Yield a client logged in as admin `admin_username`, created once per run through the CLI."""
    # random per run: the account outlives the run, and may be on a deployed stack
    password = secrets.token_urlsafe(18)
    subprocess.run(
        [*ADMIN_CLI, "create-admin", "--password-stdin", admin_username],
        input=password + "\n",
        text=True,
        check=True,
        timeout=30,
    )
    with httpx2.Client(base_url=BASE_URL) as client:
        login = client.post("/login", data={"username": admin_username, "password": password})
        assert login.status_code == 303
        yield client


@pytest.fixture
def new_invite_code(admin_client: httpx2.Client) -> Callable[[], str]:
    """Return a function that generates an invite code as the admin, displayed form."""

    def generate() -> str:
        admin_client.post("/settings/invites")
        match = _INVITE_CODE.search(admin_client.get("/settings").text)
        assert match is not None
        return match.group(1)

    return generate


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def member(client: httpx2.Client, new_invite_code: Callable[[], str]) -> httpx2.Client:
    """Return `client`, logged in as a new user."""
    username = f"it-{secrets.token_hex(4)}"
    # random per user: the account outlives the run, and may be on a deployed stack
    password = secrets.token_urlsafe(18)
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": password,
        "password_confirm": password,
    }
    assert client.post("/register", data=data).status_code == 303
    login = client.post("/login", data={"username": username, "password": password})
    assert login.status_code == 303
    return client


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


@pytest.fixture
def run_admin_cli() -> Callable[..., str]:
    """Return a function that runs an admin CLI command in the stack and returns its output."""

    def run(*args: str, input: str | None = None) -> str:
        result = subprocess.run(
            [*ADMIN_CLI, *args],
            input=input,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return result.stdout

    return run


_MAIL_BLOCK = re.compile(r"^--- mail ---\n(.*?)^--- end mail ---$", re.MULTILINE | re.DOTALL)
_URL = re.compile(r"https?://\S+")


def _mails(username: str) -> list[str]:
    result = subprocess.run(MAIL_LOG, capture_output=True, text=True, check=True, timeout=30)
    return [b for b in _MAIL_BLOCK.findall(result.stdout) if username in b]


@pytest.fixture
def mails() -> Callable[[str], list[str]]:
    """Return a function that returns the mails naming a username in the stack's mail log."""
    return _mails


@pytest.fixture
def mailed_link() -> Callable[[str, str], str]:
    """
    Return a function that finds the last mail naming a username in the stack's mail log, and
    returns the path of its first link starting with a path prefix.

    Waits up to 5 seconds for one: password reset mail is sent after the response.
    """

    def find(username: str, path_prefix: str) -> str:
        deadline = time.monotonic() + 5
        while True:
            blocks = _mails(username)
            if blocks:
                for url in _URL.findall(blocks[-1]):
                    path = urlsplit(url).path
                    if path.startswith(path_prefix):
                        return str(path)
            if time.monotonic() > deadline:
                pytest.fail(f"no {path_prefix} link in the last mail for {username}")
            time.sleep(0.2)

    return find
