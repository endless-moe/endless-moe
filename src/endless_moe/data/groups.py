from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.errors import NotFound
from endless_moe.models.group import Group, validate_group_path


class GroupNotFound(NotFound):
    def __init__(self, path: str) -> None:
        super().__init__(f"no group at {path}")
        self.path = path


async def list_groups(session: AsyncSession) -> list[Group]:
    return list(await session.scalars(select(Group).order_by(Group.path)))


async def list_group_paths(session: AsyncSession) -> set[str]:
    return set(await session.scalars(select(Group.path)))


async def get_group(session: AsyncSession, path: str) -> Group | None:
    """Return the group at `path`, case-insensitively; paths are stored lowercase."""
    path = path.lower()
    # every stored path passes the path_shape CHECK; this also keeps NUL, which Postgres
    # rejects in text parameters, out of the query
    try:
        validate_group_path(path)
    except ValueError:
        return None
    return await session.scalar(select(Group).where(Group.path == path))
