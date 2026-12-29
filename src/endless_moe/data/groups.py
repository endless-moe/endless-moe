from sqlalchemy import ColumnElement, and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.errors import NotFound
from endless_moe.models.group import Group, validate_group_path
from endless_moe.models.group_subscription import GroupSubscription


class GroupNotFound(NotFound):
    def __init__(self, path: str) -> None:
        super().__init__(f"no group at {path}")
        self.path = path


async def list_groups(session: AsyncSession) -> list[Group]:
    return list(await session.scalars(select(Group).order_by(Group.path)))


async def list_group_paths(session: AsyncSession) -> set[str]:
    return set(await session.scalars(select(Group.path)))


def _under(path: str) -> ColumnElement[bool]:
    """Match the groups at any depth under a path. `anime.episodes` is under `anime`."""
    # paths can contain "_", which is a wildcard in LIKE unless it's escaped
    return Group.path.startswith(f"{path}.", autoescape=True)


async def list_subtree_group_ids(
    session: AsyncSession, *, path: str, subscribed_by: int | None
) -> list[int]:
    """
    List the ids of the group at `path` and every group under it.

    `subscribed_by` limits the groups under it to those the user subscribes to. `a.b.c` is included
    even if they don't subscribe to `a.b`. The group at `path` is always included.
    """
    under = _under(path)
    if subscribed_by is not None:
        under = and_(
            under,
            exists().where(
                GroupSubscription.user_id == subscribed_by,
                GroupSubscription.group_id == Group.id,
            ),
        )
    return list(await session.scalars(select(Group.id).where(or_(Group.path == path, under))))


async def group_has_subgroups(session: AsyncSession, *, path: str) -> bool:
    return bool(await session.scalar(select(exists().where(_under(path)))))


async def get_group(session: AsyncSession, path: str) -> Group | None:
    """Get a group by its path, ignoring case."""
    path = path.lower()
    # skip the query when the input can't be a path. Postgres rejects text containing NUL
    try:
        validate_group_path(path)
    except ValueError:
        return None
    return await session.scalar(select(Group).where(Group.path == path))
