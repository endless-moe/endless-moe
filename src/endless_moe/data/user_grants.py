from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.user_grant import GRANT_LABELS, Grant, UserGrant


async def replace_user_grants(
    session: AsyncSession, *, user_id: int, grants: set[Grant], granted_by_id: int
) -> tuple[list[Grant], list[Grant]]:
    """
    Make user `user_id`'s site-wide grants exactly `grants`; return those added and removed.

    Both lists are in `GRANT_LABELS` order. Rows already held keep their `granted_by_id` and
    `created_at`.
    """
    rows = await session.scalars(
        select(UserGrant).where(UserGrant.user_id == user_id, UserGrant.group_id.is_(None))
    )
    held = {row.grant: row for row in rows}
    added = [grant for grant in GRANT_LABELS if grant in grants and grant not in held]
    removed = [grant for grant in GRANT_LABELS if grant in held and grant not in grants]
    for grant in removed:
        await session.delete(held[grant])
    for grant in added:
        session.add(UserGrant(user_id=user_id, grant=grant, granted_by_id=granted_by_id))
    return added, removed


async def delete_user_grants(session: AsyncSession, *, user_id: int) -> None:
    """Delete every grant row of user `user_id`."""
    await session.execute(delete(UserGrant).where(UserGrant.user_id == user_id))


async def list_user_grants(session: AsyncSession, user_id: int) -> frozenset[str]:
    """Return user `user_id`'s site-wide grant values; group-scoped rows are excluded."""
    grants = await session.scalars(
        select(UserGrant.grant).where(UserGrant.user_id == user_id, UserGrant.group_id.is_(None))
    )
    return frozenset(grants)
