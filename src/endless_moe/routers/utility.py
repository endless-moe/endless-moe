import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import Request, Response, status
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from endless_moe.deps import AppSettings
from endless_moe.routers import Router

router = Router(prefix="/utility", tags=["utility"])

# under k8s default probe timeoutSeconds (1s) with margin for HTTP overhead
CHECK_TIMEOUT_SECONDS = 0.8

Status = Literal["pass", "fail"]


class CheckResult(BaseModel):
    status: Status
    error: str | None = None


class HealthResponse(BaseModel):
    status: Status
    checks: dict[str, CheckResult]
    commit: str | None = None


@router.get("/ping", status_code=status.HTTP_204_NO_CONTENT)
async def ping() -> None:
    pass


async def _check(probe: Callable[[], Awaitable[Any]]) -> CheckResult:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            await probe()
    except Exception as exc:
        # class name only, str(exc) can leak info
        return CheckResult(status="fail", error=type(exc).__name__)
    return CheckResult(status="pass")


async def _ping_postgres(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


@router.get(
    "/healthcheck",
    response_model_exclude_none=True,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
)
async def healthcheck(
    request: Request, response: Response, settings: AppSettings
) -> HealthResponse:
    engine: AsyncEngine = request.app.state.engine
    redis: Redis = request.app.state.redis

    postgres, valkey = await asyncio.gather(
        _check(lambda: _ping_postgres(engine)),
        _check(redis.ping),
    )
    checks = {"postgres": postgres, "valkey": valkey}
    healthy = all(c.status == "pass" for c in checks.values())

    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    # an image built without the GIT_COMMIT arg has it set to ""
    return HealthResponse(
        status="pass" if healthy else "fail", checks=checks, commit=settings.git_commit or None
    )
