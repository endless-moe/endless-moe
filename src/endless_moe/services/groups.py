"""Group subscriptions, listing defaults and the groups that posts can be moved to."""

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
        Subscribe to a group but not its subgroups.

        Subscribing again keeps the time of the first subscription.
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
        """Unsubscribe from a group. Subscriptions to its subgroups stay."""
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await delete_group_subscription(self.session, user_id=actor.id, group_id=group.id)
        await self.session.commit()
        return group

    async def set_listing_default(self, actor: Viewer, path: str, view: ListingView) -> Group:
        """Save the view a group opens with for this user. Its subgroups aren't affected."""
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await set_group_listing_default(
            self.session, user_id=actor.id, group_id=group.id, view=view
        )
        await self.session.commit()
        return group

    async def clear_listing_default(self, actor: Viewer, path: str) -> Group:
        """Remove the user's default for a group. It then follows their home default."""
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        await delete_group_listing_default(self.session, user_id=actor.id, group_id=group.id)
        await self.session.commit()
        return group

    async def subscribed_paths(self, viewer: Viewer | None) -> frozenset[str]:
        if viewer is None:
            return frozenset()
        return frozenset(await list_subscribed_group_paths(self.session, user_id=viewer.id))

    async def move_targets(self, viewer: Viewer) -> list[str]:
        """
        List the paths of the groups that the viewer can move posts to, in path order.

        These are the groups they may post in. The caller has to check for `Grant.POST_MOVE`.
        """
        return [group.path for group in await list_groups(self.session) if group.may_post(viewer)]
