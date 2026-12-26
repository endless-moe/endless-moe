"""Users' group subscriptions: adding, deleting and looking them up."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, delete, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.group import Group
from endless_moe.models.group_subscription import GroupSubscription


async def add_group_subscription(
    session: AsyncSession, *, user_id: int, group_id: int, at: datetime
) -> None:
    """Subscribe user `user_id` to group `group_id` at `at`; an existing one stays as is."""
    await session.execute(
        insert(GroupSubscription)
        .values(user_id=user_id, group_id=group_id, created_at=at)
        .on_conflict_do_nothing(index_elements=["user_id", "group_id"])
    )


async def delete_group_subscription(session: AsyncSession, *, user_id: int, group_id: int) -> None:
    """Delete user `user_id`'s subscription to group `group_id`, if there is one."""
    await session.execute(
        delete(GroupSubscription).where(
            GroupSubscription.user_id == user_id, GroupSubscription.group_id == group_id
        )
    )


async def subscribe_to_all_groups(session: AsyncSession, *, user_id: int, at: datetime) -> None:
    """Subscribe user `user_id` to every group at `at`; existing subscriptions stay as they are."""
    await session.execute(
        insert(GroupSubscription)
        .from_select(
            ["user_id", "group_id", "created_at"],
            select(literal(user_id, BigInteger), Group.id, literal(at, DateTime(timezone=True))),
        )
        .on_conflict_do_nothing(index_elements=["user_id", "group_id"])
    )


async def list_subscribed_group_ids(session: AsyncSession, *, user_id: int) -> set[int]:
    """Return the ids of the groups user `user_id` subscribes to."""
    return set(
        await session.scalars(
            select(GroupSubscription.group_id).where(GroupSubscription.user_id == user_id)
        )
    )


async def list_subscribed_group_paths(session: AsyncSession, *, user_id: int) -> set[str]:
    """Return the paths of the groups user `user_id` subscribes to."""
    return set(
        await session.scalars(
            select(Group.path)
            .join(GroupSubscription, GroupSubscription.group_id == Group.id)
            .where(GroupSubscription.user_id == user_id)
        )
    )


async def delete_user_group_subscriptions(session: AsyncSession, *, user_id: int) -> None:
    """Delete every group subscription of user `user_id`."""
    await session.execute(delete(GroupSubscription).where(GroupSubscription.user_id == user_id))
