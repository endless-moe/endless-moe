"""
HTTP handling: parse requests, call services, build responses.

Routes don't take database sessions or Valkey clients and never commit; services do, reached
through dependencies like `Auth`. The healthcheck is the exception: it probes the engine and
Valkey directly.
"""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter


class Router(APIRouter):
    """
    `APIRouter` that also answers HEAD on every GET route.

    Starlette routes accept HEAD wherever they accept GET, but FastAPI's don't, so HEAD gets a
    405. Each GET route gets a HEAD twin with the same endpoint, left out of the OpenAPI schema;
    listing HEAD on the route itself would put a duplicate operation in the schema. Starlette
    drops the body of a response to HEAD, so the handler runs as it does for GET.
    """

    def add_api_route(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        super().add_api_route(path, endpoint, **kwargs)
        # FastAPI's default when no methods are given
        if "GET" in (kwargs.get("methods") or ["GET"]):
            super().add_api_route(
                path, endpoint, **{**kwargs, "methods": ["HEAD"], "include_in_schema": False}
            )
