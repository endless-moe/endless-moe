import importlib
import pkgutil
import warnings

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from endless_moe import routers
from endless_moe.routers import Router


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
