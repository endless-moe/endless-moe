"""Preference operations: users set their own view preferences."""

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_preferences import set_user_page_width, set_user_theme
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.models.viewer import Viewer


class PreferenceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_theme(self, viewer: Viewer, theme: Theme) -> None:
        """Save `theme` as `viewer`'s account theme."""
        await set_user_theme(self.session, user_id=viewer.id, theme=theme)
        await self.session.commit()

    async def set_page_width(self, viewer: Viewer, page_width: PageWidth) -> None:
        """Save `page_width` as `viewer`'s account page width."""
        await set_user_page_width(self.session, user_id=viewer.id, page_width=page_width)
        await self.session.commit()
