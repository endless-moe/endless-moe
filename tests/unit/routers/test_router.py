import importlib
import pkgutil
import warnings

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from endless_moe import routers
from endless_moe.routers import Router, is_htmx, listing_back, mod_back_url, see_other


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


@pytest.mark.parametrize("name", [module.name for module in pkgutil.iter_modules(routers.__path__)])
def test_routers_use_router(name: str) -> None:
    module = importlib.import_module(f"{routers.__name__}.{name}")

    assert type(module.router) is Router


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


@pytest.mark.parametrize(
    ("back", "expected"),
    [
        ("reports", "/mod/reports"),
        ("mail-cv2abc34", "/mod/mail/cv2abc34"),
        ("mail-CV2ABC34", "/mod/mail/cv2abc34"),
        ("", None),
        ("item", None),
        ("https://evil.example/", None),
        ("//evil.example", None),
        ("mail-", None),
        ("mail-/evil", None),
        ("mail-ab/cd", None),
        ("mail-ab\x00cd", None),
        ("/mod/mail/cv2abc34", None),
        # a listing: see test_listing_back
        ("/~anime?sort=new", "/~anime?sort=new"),
        ("/mod/reports", None),
    ],
)
def test_mod_back_url(back: str, expected: str | None) -> None:
    assert mod_back_url(back) == expected


@pytest.mark.parametrize(
    ("back", "expected"),
    [
        ("/", "/"),
        ("/?sort=new&period=7d", "/?sort=new&period=7d"),
        ("/~anime.manga?after=abc123", "/~anime.manga?after=abc123"),
        ("/?period=all&sort=comments&after=09z5x", "/?period=all&sort=comments&after=09z5x"),
        ("/~anime?sort=junk", None),
        ("/~anime?period=1y", None),
        ("/~anime?sort=", None),
        ("/~anime?after=ABC123", None),
        ("/~anime?after=x%20y", None),
        ("/~anime?after=", None),
        ("/~anime", "/~anime"),
        ("", None),
        ("//evil.example", None),
        ("https://evil.example/", None),
        ("/mod/reports", None),
        ("/~anime/abc123", None),
        ("/~anime?next=x", None),
        ("/\\evil", None),
        ("/~anime?sort", None),
        ("/~anime#top", None),
        ("/~Anime", None),
        ("~anime", None),
        ("/~anime?sort=new\\", None),
        ("http://[::1", None),
        ("/user/SomeOne", "/user/SomeOne"),
        ("/user/Some_One-2?after=abc123", "/user/Some_One-2?after=abc123"),
        ("/user/SomeOne?sort=new", None),
        ("/user/SomeOne?period=7d", None),
        ("/user/SomeOne?after=ABC123", None),
        ("/user/SomeOne/invite-tree", None),
        ("/user/-someone", None),
        ("/user/ab", None),
        ("/user/", None),
        ("/user/SomeOne#top", None),
        ("//user/SomeOne", None),
    ],
)
def test_listing_back(back: str, expected: str | None) -> None:
    assert listing_back(back) == expected
