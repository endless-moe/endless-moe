"""Preference operations: users set their own view preferences."""

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_preferences import set_user_preferences
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.models.viewer import Viewer


class PreferenceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_theme(self, viewer: Viewer, theme: Theme) -> None:
        """Save `theme` as `viewer`'s account theme."""
        await set_user_preferences(self.session, user_id=viewer.id, theme=theme.value)
        await self.session.commit()

    async def set_page_width(self, viewer: Viewer, page_width: PageWidth) -> None:
        """Save `page_width` as `viewer`'s account page width."""
        await set_user_preferences(self.session, user_id=viewer.id, page_width=page_width.value)
        await self.session.commit()

    async def set_account_preferences(
        self, viewer: Viewer, *, collapse_old_comments: bool | None = None
    ) -> None:
        """
        Save `viewer`'s preferences that exist only on the account, not on a device; a None
        argument keeps the saved value.
        """
        values = {
            name: value
            for name, value in {"collapse_old_comments": collapse_old_comments}.items()
            if value is not None
        }
        if not values:
            return
        await set_user_preferences(self.session, user_id=viewer.id, **values)
        await self.session.commit()
