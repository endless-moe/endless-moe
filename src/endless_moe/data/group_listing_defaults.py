"""Users' saved listing defaults for groups: saving, deleting and looking them up."""

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.group_listing_default import GroupListingDefault
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort


async def set_group_listing_default(
    session: AsyncSession, *, user_id: int, group_id: int, view: ListingView
) -> None:
    """Save `view` as user `user_id`'s default for group `group_id`, replacing any saved one."""
    values = {"sort": view.sort.value, "period": view.period.value}
    await session.execute(
        insert(GroupListingDefault)
        .values(user_id=user_id, group_id=group_id, **values)
        .on_conflict_do_update(index_elements=["user_id", "group_id"], set_=values)
    )


async def get_group_listing_default(
    session: AsyncSession, *, user_id: int, group_id: int
) -> ListingView | None:
    """
    Return user `user_id`'s default for group `group_id`, or `None` if none is saved or the saved
    sort or period is no longer offered.
    """
    row = (
        await session.execute(
            select(GroupListingDefault.sort, GroupListingDefault.period).where(
                GroupListingDefault.user_id == user_id, GroupListingDefault.group_id == group_id
            )
        )
    ).one_or_none()
    if row is None or row.sort not in PostSort or row.period not in ListingPeriod:
        return None
    return ListingView(PostSort(row.sort), ListingPeriod(row.period))


async def delete_group_listing_default(
    session: AsyncSession, *, user_id: int, group_id: int
) -> None:
    """Delete user `user_id`'s default for group `group_id`, if there is one."""
    await session.execute(
        delete(GroupListingDefault).where(
            GroupListingDefault.user_id == user_id, GroupListingDefault.group_id == group_id
        )
    )


async def delete_user_group_listing_defaults(session: AsyncSession, *, user_id: int) -> None:
    """Delete every group listing default of user `user_id`."""
    await session.execute(delete(GroupListingDefault).where(GroupListingDefault.user_id == user_id))
