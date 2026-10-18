from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from endless_moe.config import Settings, get_settings
from endless_moe.models.user import User
from endless_moe.services.sessions import session_user_id
from endless_moe.services.users import get_user
from endless_moe.session_cookie import read_session_token


async def get_session(request: Request) -> AsyncGenerator[AsyncSession]:
    """Yield a session for this request; uncommitted work is rolled back on close."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        yield session


def get_redis(request: Request) -> Redis:
    redis: Redis = request.app.state.redis
    return redis


DbSession = Annotated[AsyncSession, Depends(get_session)]
RedisClient = Annotated[Redis, Depends(get_redis)]
AppSettings = Annotated[Settings, Depends(get_settings)]


async def load_user(
    request: Request, session: DbSession, redis: RedisClient, settings: AppSettings
) -> User | None:
    """
    Return the logged-in user, or `None`.

    Also stored on `request.state.user` for templates. A session whose user no longer exists
    counts as logged out.
    """
    user = None
    token = read_session_token(request, settings)
    if token is not None:
        user_id = await session_user_id(redis, token)
        if user_id is not None:
            user = await get_user(session, user_id)
    request.state.user = user
    return user


CurrentUser = Annotated[User | None, Depends(load_user)]
