from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from endless_moe.config import Settings, get_settings
from endless_moe.login_cookie import read_login_token
from endless_moe.models.user import User
from endless_moe.services.auth import AuthService
from endless_moe.services.commenting import CommentingService
from endless_moe.services.inviting import InvitingService
from endless_moe.services.posting import PostingService
from endless_moe.services.user_deletion import UserDeletionService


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


def get_auth(session: DbSession, redis: RedisClient, settings: AppSettings) -> AuthService:
    return AuthService(session, redis, settings)


Auth = Annotated[AuthService, Depends(get_auth)]


def get_user_deletion(
    session: DbSession, redis: RedisClient, settings: AppSettings
) -> UserDeletionService:
    return UserDeletionService(session, redis, settings)


UserDeletion = Annotated[UserDeletionService, Depends(get_user_deletion)]


def get_posting(session: DbSession, redis: RedisClient, settings: AppSettings) -> PostingService:
    return PostingService(session, redis, settings)


Posting = Annotated[PostingService, Depends(get_posting)]


def get_commenting(session: DbSession) -> CommentingService:
    return CommentingService(session)


Commenting = Annotated[CommentingService, Depends(get_commenting)]


def get_inviting(session: DbSession, settings: AppSettings) -> InvitingService:
    return InvitingService(session, settings)


Inviting = Annotated[InvitingService, Depends(get_inviting)]


async def load_user(request: Request, auth: Auth, settings: AppSettings) -> User | None:
    """
    Return the logged-in user, or `None`.

    Also stored on `request.state.user` for templates. A session whose user no longer exists
    or is deleted counts as logged out.
    """
    user = await auth.current_user(read_login_token(request, settings))
    request.state.user = user
    return user


CurrentUser = Annotated[User | None, Depends(load_user)]
