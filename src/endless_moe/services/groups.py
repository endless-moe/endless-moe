"""
Subscribing to groups, the viewer's subscribed groups, their listing defaults, and the groups they
may move posts to.
"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.group_listing_defaults import (
    delete_group_listing_default,
    set_group_listing_default,
)
from endless_moe.data.group_subscriptions import (
    add_group_subscription,
    delete_group_subscription,
    list_subscribed_group_paths,
)
from endless_moe.data.groups import GroupNotFound, get_group, list_groups
from endless_moe.models.group import Group
from endless_moe.models.listing import ListingView
from endless_moe.models.viewer import Viewer


class GroupService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def subscribe(self, actor: Viewer, path: str) -> Group:
        """
        Subscribe `actor` to the group at `path`, leaving its subgroups out, and return the
        group; subscribing again keeps the first subscription's time.

        Raises `GroupNotFound` for an unknown group.
        """
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await add_group_subscription(
            self.session, user_id=actor.id, group_id=group.id, at=datetime.now(UTC)
        )
        await self.session.commit()
        return group

    async def unsubscribe(self, actor: Viewer, path: str) -> Group:
        """
        Remove `actor`'s subscription to the group at `path`, if any, and return the group;
        subscriptions to its subgroups stay.

        Raises `GroupNotFound` for an unknown group.
        """
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await delete_group_subscription(self.session, user_id=actor.id, group_id=group.id)
        await self.session.commit()
        return group

    async def set_listing_default(self, actor: Viewer, path: str, view: ListingView) -> Group:
        """
        Save `view` as what the group at `path` opens with for `actor`, leaving its subgroups out,
        and return the group.

        Raises `GroupNotFound` for an unknown group.
        """
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await set_group_listing_default(
            self.session, user_id=actor.id, group_id=group.id, view=view
        )
        await self.session.commit()
        return group

    async def clear_listing_default(self, actor: Viewer, path: str) -> Group:
        """
        Remove `actor`'s default for the group at `path`, if any, and return the group, which
        then follows their home default.

        Raises `GroupNotFound` for an unknown group.
        """
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await delete_group_listing_default(self.session, user_id=actor.id, group_id=group.id)
        await self.session.commit()
        return group

    async def subscribed_paths(self, viewer: Viewer | None) -> frozenset[str]:
        """Return the paths of the groups `viewer` subscribes to; empty for a logged-out viewer."""
        if viewer is None:
            return frozenset()
        return frozenset(await list_subscribed_group_paths(self.session, user_id=viewer.id))

    async def move_targets(self, viewer: Viewer) -> list[str]:
        """
        Return the paths of the groups `viewer` may post in, in path order: the ones a holder of
        `Grant.POST_MOVE` may move posts to. The grant itself isn't checked.
        """
        return [group.path for group in await list_groups(self.session) if group.may_post(viewer)]
