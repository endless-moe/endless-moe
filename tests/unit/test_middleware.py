import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from endless_moe.config import Settings
from endless_moe.main import app, create_app
from endless_moe.middleware import (
    CrossOriginProtection,
    NulRejection,
    SecurityHeaders,
    has_nul,
    security_headers,
)

HOST = "testserver"  # TestClient's default Host


async def _ok(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


@pytest.fixture
def client() -> TestClient:
    inner = Starlette(routes=[Route("/", _ok, methods=["GET", "HEAD", "OPTIONS", "POST", "PUT"])])
    return TestClient(CrossOriginProtection(inner))


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_method_cross_site_allowed(client: TestClient, method: str) -> None:
    response = client.request(
        method, "/", headers={"sec-fetch-site": "cross-site", "origin": "https://evil.example"}
    )

    assert response.status_code == 200


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_sec_fetch_site_allowed(client: TestClient, site: str) -> None:
    response = client.post("/", headers={"sec-fetch-site": site})

    assert response.status_code == 200


@pytest.mark.parametrize("site", ["cross-site", "same-site", "bogus"])
def test_sec_fetch_site_rejected(client: TestClient, site: str) -> None:
    response = client.post("/", headers={"sec-fetch-site": site})

    assert response.status_code == 403


def test_sec_fetch_site_wins_over_matching_origin(client: TestClient) -> None:
    response = client.post(
        "/", headers={"sec-fetch-site": "cross-site", "origin": f"http://{HOST}"}
    )

    assert response.status_code == 403


def test_unsafe_method_rejected(client: TestClient) -> None:
    response = client.put("/", headers={"sec-fetch-site": "cross-site"})

    assert response.status_code == 403


def test_no_headers_allowed(client: TestClient) -> None:
    assert client.post("/").status_code == 200


def test_matching_origin_allowed(client: TestClient) -> None:
    response = client.post("/", headers={"origin": f"http://{HOST}"})

    assert response.status_code == 200


@pytest.mark.parametrize(
    "origin", ["https://evil.example", f"http://{HOST}.evil.example", f"http://{HOST}:8080", "null"]
)
def test_mismatched_origin_rejected(client: TestClient, origin: str) -> None:
    response = client.post("/", headers={"origin": origin})

    assert response.status_code == 403


def test_app_rejects_cross_site_post() -> None:
    response = TestClient(app).post(
        "/register", headers={"sec-fetch-site": "cross-site"}, data={"username": "MyUser"}
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("path", "query_string"),
    [("/a\x00b", b""), ("/", b"after=%00"), ("/", b"after=a\x00"), ("/", b"%00=x")],
)
def test_has_nul(path: str, query_string: bytes) -> None:
    assert has_nul(path, query_string)


@pytest.mark.parametrize(
    ("path", "query_string"), [("/~anime", b""), ("/", b"after=abc&x=%2500"), ("/%25", b"")]
)
def test_has_no_nul(path: str, query_string: bytes) -> None:
    assert not has_nul(path, query_string)


@pytest.mark.parametrize("url", ["/a%00b", "/?after=%00"])
def test_nul_rejected(url: str) -> None:
    inner = Starlette(routes=[Route("/{rest:path}", _ok)])

    response = TestClient(NulRejection(inner)).get(url)

    assert response.status_code == 400


def test_no_nul_passed_through() -> None:
    inner = Starlette(routes=[Route("/{rest:path}", _ok)])

    assert TestClient(NulRejection(inner)).get("/~anime?after=abc").text == "ok"


def test_app_rejects_nul_url() -> None:
    response = TestClient(app).get("/?after=%00")

    assert response.status_code == 400
    assert "content-security-policy" in response.headers


async def _custom_headers(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok", headers={"x-frame-options": "SAMEORIGIN"})


async def _logged_in(request: Request) -> PlainTextResponse:
    request.state.viewer = object()
    return PlainTextResponse("ok")


def _headers_client(*, is_local: bool) -> TestClient:
    inner = Starlette(
        routes=[
            Route("/", _ok),
            Route("/exempt", _ok),
            Route("/custom", _custom_headers),
            Route("/logged-in", _logged_in),
        ]
    )
    settings = Settings(
        database_url="", redis_url="", environment="local" if is_local else "production"
    )
    return TestClient(
        SecurityHeaders(inner, csp_exempt_paths=["/exempt"], settings=lambda: settings)
    )


@pytest.fixture
def headers_client() -> TestClient:
    return _headers_client(is_local=False)


@pytest.mark.parametrize("is_local", [False, True])
def test_security_headers_added(is_local: bool) -> None:
    response = _headers_client(is_local=is_local).get("/")

    for name, value in security_headers(is_local=is_local).items():
        assert response.headers[name] == value


def test_csp_blocks_framing_and_third_party() -> None:
    csp = security_headers(is_local=False)["content-security-policy"]

    assert "frame-ancestors 'none'" in csp
    assert "default-src 'self'" in csp
    assert "unsafe-inline" not in csp


def test_https_headers_in_production() -> None:
    headers = security_headers(is_local=False)

    assert "upgrade-insecure-requests" in headers["content-security-policy"]
    assert headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


def test_local_drops_https_headers() -> None:
    headers = security_headers(is_local=True)

    assert "upgrade-insecure-requests" not in headers["content-security-policy"]
    assert "strict-transport-security" not in headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]


def test_csp_exempt_path(headers_client: TestClient) -> None:
    response = headers_client.get("/exempt")

    assert "content-security-policy" not in response.headers
    assert response.headers["x-frame-options"] == "DENY"


def test_response_value_kept(headers_client: TestClient) -> None:
    response = headers_client.get("/custom")

    assert response.headers.get_list("x-frame-options") == ["SAMEORIGIN"]


def test_logged_in_private(headers_client: TestClient) -> None:
    assert headers_client.get("/logged-in").headers["cache-control"] == "private, no-store"


def test_logged_out_cache_unset(headers_client: TestClient) -> None:
    assert "cache-control" not in headers_client.get("/").headers


def test_app_rejection_has_security_headers() -> None:
    response = TestClient(app).post("/register", headers={"sec-fetch-site": "cross-site"})

    assert response.status_code == 403
    assert response.headers["x-frame-options"] == "DENY"


def test_app_static_has_security_headers() -> None:
    response = TestClient(app).get("/static/css/main.css")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cross-origin-resource-policy"] == "same-origin"


@pytest.mark.parametrize("path", ["js/htmx-4.0.0.min.js", "js/htmx-forms.js", "js/auto-submit.js"])
def test_app_static_htmx_has_security_headers(path: str) -> None:
    response = TestClient(app).get(f"/static/{path}")

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cross-origin-resource-policy"] == "same-origin"


def test_app_docs_exempt_from_csp() -> None:
    response = TestClient(create_app(Settings(environment="local"))).get("/api-docs")

    assert response.status_code == 200
    assert "content-security-policy" not in response.headers


async def test_non_http_scope_passed_through() -> None:
    seen: list[tuple[Scope, Receive, Send]] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append((scope, receive, send))

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        pass

    scope: Scope = {"type": "lifespan"}
    await SecurityHeaders(inner)(scope, receive, send)

    assert seen == [(scope, receive, send)]
