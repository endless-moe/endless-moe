from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from endless_moe.error_pages import banned_page, not_allowed_page
from endless_moe.errors import Banned, NotAllowed
from endless_moe.main import app
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.templating import STATIC_DIR

client = TestClient(app)

BAN = ViewerBan(id=1, expires_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC))


def _banned_client(ban: ViewerBan, conversation_slug: str | None = None) -> TestClient:
    """Return a client for an app whose routes run as a user with `ban` open, then refuse."""
    banned_app = FastAPI(exception_handlers={NotAllowed: not_allowed_page, Banned: banned_page})
    banned_app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def as_banned_user(request: Request) -> None:
        request.state.viewer = Viewer(
            id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=ban
        )
        if conversation_slug is not None:
            request.state.ban_conversation_slug = conversation_slug

    @banned_app.post("/banned")
    async def banned(request: Request) -> None:
        as_banned_user(request)
        raise Banned

    @banned_app.post("/not-allowed")
    async def not_allowed(request: Request) -> None:
        as_banned_user(request)
        raise NotAllowed

    return TestClient(banned_app)


def test_unknown_page_renders_html() -> None:
    response = client.get("/no-such-page")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "404 Not Found" in response.text
    assert 'href="/"' in response.text


def test_method_not_allowed_keeps_allow_header() -> None:
    response = client.get("/logout")

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert "405 Method Not Allowed" in response.text


def test_utility_routes_keep_json() -> None:
    response = client.get("/utility/no-such-check")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_banned_page() -> None:
    response = _banned_client(BAN).post("/banned")

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "Account banned" in response.text
    assert "This action isn't available while the account is banned." in response.text
    assert 'class="ban-notice"' in response.text
    assert "Your account is banned until" in response.text
    assert "2026-12-01 09:30 UTC" in response.text


def test_not_allowed_page_carries_notice() -> None:
    response = _banned_client(BAN).post("/not-allowed")

    assert response.status_code == 403
    assert "403 Forbidden" in response.text
    assert "Account banned" not in response.text
    assert "Your account is banned until" in response.text


def test_notice_permanent() -> None:
    response = _banned_client(ViewerBan(id=1, expires_at=None)).post("/banned")

    assert "Your account is banned permanently." in response.text
    assert "until" not in response.text


def test_notice_links_to_moderators_without_conversation() -> None:
    response = _banned_client(BAN).post("/banned")

    assert '<a href="/messages/mods">Message the moderators</a>' in response.text
    assert "Conversation with the moderators" not in response.text


def test_notice_links_to_ban_conversation() -> None:
    response = _banned_client(BAN, conversation_slug="convslug").post("/banned")

    assert '<a href="/messages/convslug">Conversation with the moderators</a>' in response.text
