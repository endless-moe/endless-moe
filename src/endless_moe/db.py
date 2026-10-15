import logging
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from endless_moe.lib.slug import generate_slug
from endless_moe.models.base import SlugMixin

logger = logging.getLogger(__name__)

# each retry searches a space 32x larger, so exhausting this means generation is broken
MAX_SLUG_ATTEMPTS = 6


def create_engine(database_url: str) -> AsyncEngine:
    # hide_parameters keeps bound values (hashes, tokens) out of SQL logs and exceptions
    return create_async_engine(database_url, pool_pre_ping=True, hide_parameters=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # no expiry on commit, so returned objects stay readable without a lazy load
    return async_sessionmaker(engine, expire_on_commit=False)


async def insert_with_slug[ModelT: SlugMixin](
    session: AsyncSession, model: type[ModelT], **values: Any
) -> ModelT:
    """
    Insert and return a row with a fresh slug, one character longer per collision.

    Only the colliding row grows; the next insert starts at `slug_length` again. Each retry
    draws a new slug rather than extending the old one, which would reveal the taken one.
    ON CONFLICT targets only the slug, so other constraint violations raise normally.
    """
    for attempt in range(MAX_SLUG_ATTEMPTS):
        length = model.slug_length + attempt
        statement = (
            insert(model)
            .values(slug=generate_slug(length), **values)
            .on_conflict_do_nothing(index_elements=["slug"])
            .returning(model)
        )
        instance = (await session.execute(statement)).scalar_one_or_none()
        if instance is not None:
            return instance
        logger.info("slug collision on %s at length %d", model.__name__, length)

    raise RuntimeError(f"no free slug for {model.__name__} after {MAX_SLUG_ATTEMPTS} attempts")
