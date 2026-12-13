from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.user_preferences import PageWidth, Theme, UserPreferences


async def set_user_theme(session: AsyncSession, *, user_id: int, theme: Theme) -> None:
    """Save `theme` as user `user_id`'s account theme, creating their preferences row if needed."""
    await session.execute(
        insert(UserPreferences)
        .values(user_id=user_id, theme=theme.value)
        .on_conflict_do_update(index_elements=["user_id"], set_={"theme": theme.value})
    )


async def set_user_page_width(
    session: AsyncSession, *, user_id: int, page_width: PageWidth
) -> None:
    """
    Save `page_width` as user `user_id`'s account page width, creating their preferences row
    if needed.
    """
    await session.execute(
        insert(UserPreferences)
        .values(user_id=user_id, page_width=page_width.value)
        .on_conflict_do_update(index_elements=["user_id"], set_={"page_width": page_width.value})
    )


async def delete_user_preferences(session: AsyncSession, *, user_id: int) -> None:
    """Delete user `user_id`'s preferences row, if any."""
    await session.execute(delete(UserPreferences).where(UserPreferences.user_id == user_id))
