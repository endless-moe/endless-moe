from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.user_preferences import UserPreferences


async def set_user_preferences(
    session: AsyncSession, *, user_id: int, **values: str | bool
) -> None:
    """
    Save the given preferences on a user's account. The others keep their values.

    The names in `values` are `UserPreferences` columns.
    """
    await session.execute(
        insert(UserPreferences)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(index_elements=["user_id"], set_=values)
    )


async def delete_user_preferences(session: AsyncSession, *, user_id: int) -> None:
    await session.execute(delete(UserPreferences).where(UserPreferences.user_id == user_id))
