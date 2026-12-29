"""Rows of the curated tag list."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.db import insert_with_slug
from endless_moe.lib.slug import is_slug
from endless_moe.models.listed_tag import ListedTag


async def list_listed_tags(session: AsyncSession) -> list[ListedTag]:
    """Get every listed tag in any order, including retired ones. `TagList` sorts them."""
    return list(await session.scalars(select(ListedTag)))


async def get_listed_tag(
    session: AsyncSession, slug: str, *, lock: bool = False
) -> ListedTag | None:
    """
    Get a listed tag, including retired ones.

    With `lock`, the row stays locked until the transaction ends. Its values are read again even if
    the session already had the tag.
    """
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = select(ListedTag).where(ListedTag.slug == slug)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def create_listed_tag(
    session: AsyncSession,
    *,
    path: str,
    description: str | None,
    hue: int | None,
    any_subtag: bool,
    mod_only: bool,
) -> ListedTag:
    return await insert_with_slug(
        session,
        ListedTag,
        path=path,
        description=description,
        hue=hue,
        any_subtag=any_subtag,
        mod_only=mod_only,
    )
