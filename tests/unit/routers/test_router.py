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
from tests.unit.routers.pages import HTMX, referer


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

    The endpoint doesn't run because `current_viewer` records the name and ends with a 404.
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
    """Return a request to http://testserver/x."""
    sent = {"Host": "testserver", **headers}
    return Request(
        {
            "type": "http",
            "method": method,
            "scheme": "http",
            "server": ("testserver", 80),
            "path": "/x",
            "query_string": b"",
            "headers": [(name.lower().encode(), value.encode()) for name, value in sent.items()],
        }
    )


@pytest.mark.parametrize(
    ("method", "headers", "expected"),
    [
        ("POST", {"HX-Request": "true"}, True),
        ("POST", {}, False),
        ("POST", {"HX-Request": "false"}, False),
        # GET routes with a fragment for htmx check the header themselves
        ("GET", {"HX-Request": "true"}, False),
    ],
)
def test_is_htmx(method: str, headers: dict[str, str], expected: bool) -> None:
    assert is_htmx(_request(headers, method)) is expected


def test_see_other_plain() -> None:
    response = see_other(_request({}), "/x")

    assert response.status_code == 303
    assert response.headers["location"] == "/x"


def test_see_other_htmx() -> None:
    response = see_other(_request(HTMX), "/x")

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/x"
    assert "location" not in response.headers
    assert response.body == b""


_LISTING = OriginKind.POST_LISTING
_POST = PageOrigin("/~anime/abc123", OriginKind.POST)
_USER = OriginKind.USER
# paths checked the same whether they arrive as `back` or in `Referer`
_PATHS: list[tuple[str, PageOrigin | None]] = [
    ("/", PageOrigin("/", _LISTING)),
    ("/?sort=new&period=7d", PageOrigin("/?sort=new&period=7d", _LISTING)),
    ("/?sort=votes&period=7d", PageOrigin("/?sort=votes&period=7d", _LISTING)),
    ("/~anime", PageOrigin("/~anime", _LISTING)),
    ("/~anime.manga?after=abc123", PageOrigin("/~anime.manga?after=abc123", _LISTING)),
    ("/?sort=old&before=abc123", PageOrigin("/?sort=old&before=abc123", _LISTING)),
    ("/~anime?before=abc123", PageOrigin("/~anime?before=abc123", _LISTING)),
    ("/~anime?all_subgroups=1", PageOrigin("/~anime?all_subgroups=1", _LISTING)),
    (
        "/~anime?sort=new&tag=series.re%3Azero",
        PageOrigin("/~anime?sort=new&tag=series.re%3Azero", _LISTING),
    ),
    ("/?tag=ask&all_groups=1", PageOrigin("/?tag=ask&all_groups=1", _LISTING)),
    ("/?unfiltered=1&tag=ask", PageOrigin("/?unfiltered=1&tag=ask", _LISTING)),
    ("/?domain=example.com", PageOrigin("/?domain=example.com", _LISTING)),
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
    ("/votes", PageOrigin("/votes", OriginKind.VOTES)),
    (
        "/votes?type=comment&after=1734567890123456",
        PageOrigin("/votes?type=comment&after=1734567890123456", OriginKind.VOTES),
    ),
    (
        "/votes?before=1734567890123456",
        PageOrigin("/votes?before=1734567890123456", OriginKind.VOTES),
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
    ("/ignored/tags", PageOrigin("/ignored/tags", OriginKind.IGNORED_TAGS)),
    ("/ignored/tags/add", PageOrigin("/ignored/tags", OriginKind.IGNORED_TAGS)),
    ("/groups", PageOrigin("/groups", OriginKind.GROUPS)),
    # keys the page doesn't read and the fragment are dropped
    ("/groups?sort=new", PageOrigin("/groups", OriginKind.GROUPS)),
    ("/ignored?type=post", PageOrigin("/ignored", OriginKind.IGNORED)),
    ("/ignored/tags?x=1", PageOrigin("/ignored/tags", OriginKind.IGNORED_TAGS)),
    ("/~anime?sort=new&utm=x", PageOrigin("/~anime?sort=new", _LISTING)),
    ("/~anime?utm", PageOrigin("/~anime", _LISTING)),
    ("/~anime#top", PageOrigin("/~anime", _LISTING)),
    ("/user/SomeOne?sort=new", PageOrigin("/user/SomeOne", _USER)),
    ("/mod/mail/cv2abc34?x=1", PageOrigin("/mod/mail/cv2abc34", OriginKind.MAIL)),
    ("/~anime/abc123?after=abc123", _POST),
    ("/mod/log?sort=new", PageOrigin("/mod/log", OriginKind.MOD_LOG)),
    # values the page doesn't accept and repeated keys
    ("/~anime?sort=junk", None),
    ("/~anime?period=1y", None),
    ("/~anime?all_subgroups=0", None),
    ("/?tag=a..b", None),
    ("/?domain=a%2Fb", None),
    ("/?tag=ask&all_groups=2", None),
    ("/?unfiltered=2", None),
    ("/~anime?sort=", None),
    ("/~anime?sort", None),
    ("/~anime?sort=new&sort=old", None),
    ("/~anime?after=x%20y", None),
    ("/~anime?before=x%20y", None),
    # user pages use time cursors instead of post slugs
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
    ("/votes?type=junk", None),
    ("/votes?after=12-ABC", None),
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
    # slugs can't contain u or i
    ("/~anime/submit", None),
    ("/~anime/abc123/comments/xyz", None),
    ("/user/SomeOne/invite-tree", None),
    ("/user/-someone", None),
    ("/~Anime", None),
    ("/settings", None),
    ("/\\evil", None),
    ("/~anime?sort=new\\", None),
]


def _current_url(url: str) -> dict[str, str]:
    """Return the headers htmx sends from the page at `url`."""
    return {**HTMX, "HX-Current-URL": url}


@pytest.mark.parametrize(
    ("headers", "back", "expected"),
    [
        ({}, "", None),
        *(pytest.param(referer(path), "", page, id=f"referer {path}") for path, page in _PATHS),
        ({"Referer": "https://testserver/"}, "", None),
        ({"Referer": "http://evil.example/"}, "", None),
        ({"Referer": "http://testserver.evil.example/~anime"}, "", None),
        ({"Referer": "http://user@testserver/"}, "", None),
        ({"Referer": "http://testserver:8080/"}, "", None),
        ({"Referer": "/~anime"}, "", None),
        ({"Referer": "not a url"}, "", None),
        ({"Referer": "http://[::1"}, "", None),
        *(pytest.param({}, path, page, id=f"back {path}") for path, page in _PATHS),
        ({}, "//evil.example", None),
        ({}, "https://evil.example/", None),
        ({}, "http://testserver/~anime", None),
        ({}, "~anime", None),
        ({}, "reports", None),
        ({}, "item", None),
        ({}, "modlog", None),
        ({}, "mail-cv2abc34", None),
        ({}, "http://[::1", None),
        # `back` wins over Referer even if it's not accepted
        (referer("/~anime"), "/mod/log", PageOrigin("/mod/log", OriginKind.MOD_LOG)),
        (referer("/~anime"), "/settings", None),
        # htmx sends the page's URL itself. it's only used without a Referer
        (
            _current_url("http://testserver/~anime?sort=new&utm=x"),
            "",
            PageOrigin("/~anime?sort=new", _LISTING),
        ),
        (_current_url("http://testserver/~anime/abc123/a_title"), "", _POST),
        (_current_url("http://evil.example/~anime"), "", None),
        (_current_url("https://testserver/~anime"), "", None),
        (_current_url("/~anime"), "", None),
        (
            {**_current_url("http://testserver/~anime"), **referer("/mod/log")},
            "",
            PageOrigin("/mod/log", OriginKind.MOD_LOG),
        ),
        (
            {**_current_url("http://testserver/~anime"), "Referer": "http://evil.example/"},
            "",
            None,
        ),
    ],
)
def test_page_origin(headers: dict[str, str], back: str, expected: PageOrigin | None) -> None:
    assert page_origin(_request(headers), back) == expected


def test_page_origin_current_url_needs_htmx_post() -> None:
    request = _request(_current_url("http://testserver/~anime"), "GET")

    assert page_origin(request) is None
