import importlib
import pkgutil
import warnings
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from endless_moe import routers
from endless_moe.deps import current_viewer
from endless_moe.main import app as main_app
from endless_moe.routers import (
    OriginKind,
    PageOrigin,
    Router,
    is_htmx,
    page_origin,
    see_other,
)


@pytest.fixture
def app() -> FastAPI:
    router = Router(prefix="/prefix")

    @router.get("/get", name="get_route")
    async def get_route() -> dict[str, str]:
        return {"key": "value"}

    @router.post("/post")
    async def post_route() -> None:
        pass

    @router.api_route("/default")
    async def default_route() -> None:
        pass

    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def test_head_on_get_route(client: TestClient) -> None:
    response = client.head("/prefix/get")

    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-length"] == str(len(client.get("/prefix/get").content))


def test_head_on_route_without_methods(client: TestClient) -> None:
    response = client.head("/prefix/default")

    assert response.status_code == 200


def test_head_on_post_route_not_allowed(client: TestClient) -> None:
    response = client.head("/prefix/post")

    assert response.status_code == 405


def test_head_left_out_of_schema(client: TestClient) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # e.g. FastAPI's duplicate operation ID warning
        paths = client.get("/openapi.json").json()["paths"]

    assert {path: list(operations) for path, operations in paths.items()} == {
        "/prefix/get": ["get"],
        "/prefix/post": ["post"],
        "/prefix/default": ["get"],
    }
    assert paths["/prefix/get"]["get"]["operationId"] == "get_route_prefix_get_get"


def test_url_for_resolves_to_get_route(app: FastAPI) -> None:
    assert app.url_path_for("get_route") == "/prefix/get"


@pytest.mark.parametrize(
    "name",
    [
        module.name
        for module in pkgutil.iter_modules(routers.__path__)
        # shared code without routes
        if not module.name.startswith("_")
    ],
)
def test_routers_use_router(name: str) -> None:
    module = importlib.import_module(f"{routers.__name__}.{name}")

    assert type(module.router) is Router


@pytest.fixture
def reached() -> Iterator[list[str]]:
    """
    Return a list that gets the name of each endpoint a request to the real app reaches.

    The dependency every page's router runs first records it and ends the request with a 404.
    """
    names: list[str] = []

    async def record(request: Request) -> None:
        request.state.viewer = None
        names.append(request.scope["endpoint"].__name__)
        raise HTTPException(404)

    main_app.dependency_overrides[current_viewer] = record
    yield names
    main_app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("method", "path", "endpoint"),
    [
        ("GET", "/~anime/submit", "submit_form"),
        ("POST", "/~anime/submit", "submit"),
        ("GET", "/~anime/abc123", "post_page"),
        ("GET", "/~anime/abc123/_source", "post_source"),
        ("GET", "/~anime/abc123/_body", "post_body"),
        ("GET", "/~anime/abc123/some_title", "post_page_titled"),
    ],
)
def test_overlapping_paths(reached: list[str], method: str, path: str, endpoint: str) -> None:
    TestClient(main_app).request(method, path)

    assert reached == [endpoint]


def _request(headers: dict[str, str], method: str = "POST") -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        }
    )


@pytest.mark.parametrize(
    ("headers", "expected"),
    [({"HX-Request": "true"}, True), ({}, False), ({"HX-Request": "false"}, False)],
)
def test_is_htmx(headers: dict[str, str], expected: bool) -> None:
    assert is_htmx(_request(headers)) is expected


def test_is_htmx_get() -> None:
    # only POST responses change shape, so GET responses need no Vary: HX-Request
    assert is_htmx(_request({"HX-Request": "true"}, method="GET")) is False


def test_see_other_plain() -> None:
    response = see_other(_request({}), "/x")

    assert response.status_code == 303
    assert response.headers["location"] == "/x"


def test_see_other_htmx() -> None:
    response = see_other(_request({"HX-Request": "true"}), "/x")

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/x"
    assert "location" not in response.headers
    assert response.body == b""


def _origin_request(
    referer: str | None = None, *, current_url: str | None = None, method: str = "POST"
) -> Request:
    headers = [(b"host", b"testserver")]
    if referer is not None:
        headers.append((b"referer", referer.encode()))
    if current_url is not None:
        headers += [(b"hx-request", b"true"), (b"hx-current-url", current_url.encode())]
    return Request(
        {
            "type": "http",
            "method": method,
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/x",
            "query_string": b"",
            "headers": headers,
        }
    )


_LISTING = OriginKind.POST_LISTING
_POST = PageOrigin("/~anime/abc123", OriginKind.POST)
_USER = OriginKind.USER
# paths checked the same whether they arrive as `back` or in `Referer`
_PATHS: list[tuple[str, PageOrigin | None]] = [
    ("/", PageOrigin("/", _LISTING)),
    ("/?sort=new&period=7d", PageOrigin("/?sort=new&period=7d", _LISTING)),
    ("/~anime", PageOrigin("/~anime", _LISTING)),
    ("/~anime.manga?after=abc123", PageOrigin("/~anime.manga?after=abc123", _LISTING)),
    ("/?sort=old&before=abc123", PageOrigin("/?sort=old&before=abc123", _LISTING)),
    ("/~anime?before=abc123", PageOrigin("/~anime?before=abc123", _LISTING)),
    ("/~anime?all_subgroups=1", PageOrigin("/~anime?all_subgroups=1", _LISTING)),
    ("/user/SomeOne", PageOrigin("/user/SomeOne", _USER)),
    (
        "/user/SomeOne?type=comment&after=1734567890123456",
        PageOrigin("/user/SomeOne?type=comment&after=1734567890123456", _USER),
    ),
    ("/user/SomeOne?type=post", PageOrigin("/user/SomeOne?type=post", _USER)),
    (
        "/user/SomeOne?type=post&before=1734567890123456",
        PageOrigin("/user/SomeOne?type=post&before=1734567890123456", _USER),
    ),
    (
        "/user/SomeOne?before=1734567890123456",
        PageOrigin("/user/SomeOne?before=1734567890123456", _USER),
    ),
    (
        "/user/SomeOne?after=1734567890123456",
        PageOrigin("/user/SomeOne?after=1734567890123456", _USER),
    ),
    ("/~anime/abc123", _POST),
    ("/~anime/abc123/some_title", _POST),
    ("/~anime/abc123/%E3%81%82", _POST),
    ("/mod/reports", PageOrigin("/mod/reports", OriginKind.REPORTS)),
    ("/mod/reports?after=abc123", PageOrigin("/mod/reports?after=abc123", OriginKind.REPORTS)),
    ("/mod/reports?before=abc123", PageOrigin("/mod/reports?before=abc123", OriginKind.REPORTS)),
    ("/mod/mail/cv2abc34", PageOrigin("/mod/mail/cv2abc34", OriginKind.MAIL)),
    ("/mod/log", PageOrigin("/mod/log", OriginKind.MOD_LOG)),
    ("/mod/log?after=abc123", PageOrigin("/mod/log?after=abc123", OriginKind.MOD_LOG)),
    ("/mod/log?before=abc123", PageOrigin("/mod/log?before=abc123", OriginKind.MOD_LOG)),
    ("/notifications", PageOrigin("/notifications", OriginKind.NOTIFICATIONS)),
    (
        "/notifications?after=abc123",
        PageOrigin("/notifications?after=abc123", OriginKind.NOTIFICATIONS),
    ),
    (
        "/notifications?before=abc123",
        PageOrigin("/notifications?before=abc123", OriginKind.NOTIFICATIONS),
    ),
    ("/bookmarks", PageOrigin("/bookmarks", OriginKind.BOOKMARKS)),
    (
        "/bookmarks?type=post&after=1734567890123456",
        PageOrigin("/bookmarks?type=post&after=1734567890123456", OriginKind.BOOKMARKS),
    ),
    ("/bookmarks?type=comment", PageOrigin("/bookmarks?type=comment", OriginKind.BOOKMARKS)),
    (
        "/bookmarks?type=comment&before=1734567890123456",
        PageOrigin("/bookmarks?type=comment&before=1734567890123456", OriginKind.BOOKMARKS),
    ),
    (
        "/bookmarks?before=1734567890123456",
        PageOrigin("/bookmarks?before=1734567890123456", OriginKind.BOOKMARKS),
    ),
    # the All tab has no type
    (
        "/bookmarks?after=1734567890123456",
        PageOrigin("/bookmarks?after=1734567890123456", OriginKind.BOOKMARKS),
    ),
    ("/ignored", PageOrigin("/ignored", OriginKind.IGNORED)),
    (
        "/ignored?after=1734567890123456",
        PageOrigin("/ignored?after=1734567890123456", OriginKind.IGNORED),
    ),
    (
        "/ignored?before=1734567890123456",
        PageOrigin("/ignored?before=1734567890123456", OriginKind.IGNORED),
    ),
    ("/groups", PageOrigin("/groups", OriginKind.GROUPS)),
    # keys the page doesn't read and the fragment are dropped
    ("/groups?sort=new", PageOrigin("/groups", OriginKind.GROUPS)),
    ("/ignored?type=post", PageOrigin("/ignored", OriginKind.IGNORED)),
    ("/~anime?sort=new&utm=x", PageOrigin("/~anime?sort=new", _LISTING)),
    ("/~anime?utm", PageOrigin("/~anime", _LISTING)),
    ("/~anime#top", PageOrigin("/~anime", _LISTING)),
    ("/user/SomeOne?sort=new", PageOrigin("/user/SomeOne", _USER)),
    ("/mod/mail/cv2abc34?x=1", PageOrigin("/mod/mail/cv2abc34", OriginKind.MAIL)),
    ("/~anime/abc123?after=abc123", _POST),
    ("/mod/log?sort=new", PageOrigin("/mod/log", OriginKind.MOD_LOG)),
    # a value the page wouldn't accept, or a key it reads given twice
    ("/~anime?sort=junk", None),
    ("/~anime?period=1y", None),
    ("/~anime?all_subgroups=0", None),
    ("/~anime?sort=", None),
    ("/~anime?sort", None),
    ("/~anime?sort=new&sort=old", None),
    ("/~anime?after=x%20y", None),
    ("/~anime?before=x%20y", None),
    # a post slug, the user page's cursor before the time cursor
    ("/user/SomeOne?after=abc123", None),
    ("/user/SomeOne?before=abc123", None),
    ("/user/SomeOne?type=all", None),
    ("/user/SomeOne?type=junk", None),
    ("/mod/reports?after=ABC123", None),
    ("/mod/log?after=", None),
    ("/mod/reports?before=ABC123", None),
    ("/mod/log?before=", None),
    ("/notifications?after=ABC", None),
    ("/notifications?before=ABC", None),
    ("/bookmarks?type=junk", None),
    ("/bookmarks?type=all", None),
    ("/bookmarks?after=1734567890123456-abc12", None),
    ("/bookmarks?after=12-ABC", None),
    ("/bookmarks?before=12-ABC", None),
    ("/ignored?after=12-ABC", None),
    ("/ignored?before=abc123", None),
    # paths off the allowlist
    ("/mod/mail/CV2ABC34", None),
    ("/mod/mail/", None),
    ("/mod/mail/cv2abc34/x", None),
    ("/mod/notes/someone", None),
    ("/mod/reportsx", None),
    ("/groups/", None),
    ("/~anime/ABC123", None),
    ("/~anime/abc123/", None),
    # a slug never spells "submit"
    ("/~anime/submit", None),
    ("/~anime/abc123/comments/xyz", None),
    ("/user/SomeOne/invite-tree", None),
    ("/user/-someone", None),
    ("/~Anime", None),
    ("/settings", None),
    ("/\\evil", None),
    ("/~anime?sort=new\\", None),
]


@pytest.mark.parametrize(
    ("referer", "expected"),
    [
        *((f"http://testserver{path}", expected) for path, expected in _PATHS),
        ("https://testserver/", None),
        ("http://evil.example/", None),
        ("http://testserver.evil.example/~anime", None),
        ("http://user@testserver/", None),
        ("http://testserver:8080/", None),
        ("/~anime", None),
        ("not a url", None),
        ("http://[::1", None),
    ],
)
def test_page_origin_referer(referer: str, expected: PageOrigin | None) -> None:
    assert page_origin(_origin_request(referer)) == expected


def test_page_origin_no_referer() -> None:
    assert page_origin(_origin_request()) is None


@pytest.mark.parametrize(
    ("back", "expected"),
    [
        *_PATHS,
        ("//evil.example", None),
        ("https://evil.example/", None),
        ("http://testserver/~anime", None),
        ("~anime", None),
        ("reports", None),
        ("item", None),
        ("modlog", None),
        ("mail-cv2abc34", None),
        ("http://[::1", None),
    ],
)
def test_page_origin_back(back: str, expected: PageOrigin | None) -> None:
    assert page_origin(_origin_request(), back) == expected


def test_page_origin_back_over_referer() -> None:
    request = _origin_request("http://testserver/~anime")

    assert page_origin(request, "/mod/log") == PageOrigin("/mod/log", OriginKind.MOD_LOG)


def test_page_origin_invalid_back_ignores_referer() -> None:
    assert page_origin(_origin_request("http://testserver/~anime"), "/settings") is None


def test_page_origin_empty_back_uses_referer() -> None:
    request = _origin_request("http://testserver/~anime")

    assert page_origin(request, "") == PageOrigin("/~anime", _LISTING)


@pytest.mark.parametrize(
    ("current_url", "expected"),
    [
        ("http://testserver/~anime?sort=new&utm=x", PageOrigin("/~anime?sort=new", _LISTING)),
        ("http://testserver/~anime/abc123/a_title", _POST),
        ("http://evil.example/~anime", None),
        ("https://testserver/~anime", None),
        ("/~anime", None),
    ],
)
def test_page_origin_htmx_current_url(current_url: str, expected: PageOrigin | None) -> None:
    # a Referer-less htmx request: htmx sends the page's URL itself
    assert page_origin(_origin_request(current_url=current_url)) == expected


def test_page_origin_referer_over_current_url() -> None:
    request = _origin_request("http://testserver/mod/log", current_url="http://testserver/~anime")

    assert page_origin(request) == PageOrigin("/mod/log", OriginKind.MOD_LOG)


def test_page_origin_invalid_referer_ignores_current_url() -> None:
    request = _origin_request("http://evil.example/", current_url="http://testserver/~anime")

    assert page_origin(request) is None


def test_page_origin_current_url_needs_htmx_post() -> None:
    request = _origin_request(current_url="http://testserver/~anime", method="GET")

    assert page_origin(request) is None
