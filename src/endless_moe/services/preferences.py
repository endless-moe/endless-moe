"""Preference operations: users set their own view preferences."""

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_preferences import set_user_theme
from endless_moe.models.user_preferences import Theme
from endless_moe.models.viewer import Viewer


class PreferenceService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_theme(self, viewer: Viewer, theme: Theme) -> None:
        """Save `theme` as `viewer`'s account theme."""
        await set_user_theme(self.session, user_id=viewer.id, theme=theme)
        await self.session.commit()
