from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, any_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.ignore import ListingIgnore
from endless_moe.models.listing import FilterKind, ListingFilter
from endless_moe.models.post import Post


def _to_path(kind: FilterKind, value: Any) -> ColumnElement[Any]:
    """Convert a tag or domain to its `ltree` path. `value` is text or a column."""
    return func.tag_path(value) if kind is FilterKind.TAG else func.domain_path(value)


def _is_ignore_of(user_id: int, ignored: ListingFilter) -> ColumnElement[bool]:
    """
    Build the condition for a user's ignores that match the same posts as `ignored`.

    The text can differ. "re:zero" and "re zero" have the same path.
    """
    return and_(
        ListingIgnore.user_id == user_id,
        ListingIgnore.kind == ignored.kind.value,
        _to_path(ignored.kind, ListingIgnore.value) == _to_path(ignored.kind, ignored.value),
    )


async def add_listing_ignore(
    session: AsyncSession, *, user_id: int, ignored: ListingFilter, at: datetime
) -> None:
    """Ignore a tag or domain. If it's already ignored, the time it was ignored stays the same."""
    await session.execute(
        insert(ListingIgnore)
        .values(user_id=user_id, kind=ignored.kind.value, value=ignored.value, created_at=at)
        .on_conflict_do_nothing(index_elements=["user_id", "kind", "value"])
    )


async def delete_listing_ignore(
    session: AsyncSession, *, user_id: int, ignored: ListingFilter
) -> None:
    """Delete a user's ignore of a tag or domain, even if it's spelled differently."""
    await session.execute(delete(ListingIgnore).where(_is_ignore_of(user_id, ignored)))


async def has_listing_ignore(
    session: AsyncSession, *, user_id: int, ignored: ListingFilter
) -> bool:
    """
    Check if a user ignores this tag or domain, even if it's spelled differently.

    Ignored parents don't count.
    """
    return bool(await session.scalar(select(exists().where(_is_ignore_of(user_id, ignored)))))


async def count_listing_ignores(session: AsyncSession, *, user_id: int) -> int:
    """Count a user's ignored tags and domains together."""
    count = await session.scalar(
        select(func.count()).select_from(ListingIgnore).where(ListingIgnore.user_id == user_id)
    )
    return count or 0


async def list_listing_ignores(session: AsyncSession, *, user_id: int) -> list[ListingFilter]:
    """List a user's ignored tags and domains, most recently ignored first."""
    rows = await session.execute(
        select(ListingIgnore.kind, ListingIgnore.value)
        .where(ListingIgnore.user_id == user_id)
        .order_by(ListingIgnore.created_at.desc(), ListingIgnore.value)
    )
    return [ListingFilter(FilterKind(kind), value) for kind, value in rows.all()]


async def delete_user_listing_ignores(session: AsyncSession, *, user_id: int) -> None:
    await session.execute(delete(ListingIgnore).where(ListingIgnore.user_id == user_id))


def _ignored_paths(
    kind: FilterKind, *, user_id: int, viewed: ListingFilter | None
) -> Select[tuple[Any]]:
    """
    Select a user's ignores of one kind as `ltree` paths.

    `viewed` is what the listing is filtered by. Ignores on it and its parents are left out.
    """
    path = _to_path(kind, ListingIgnore.value)
    query = select(path).where(ListingIgnore.user_id == user_id, ListingIgnore.kind == kind.value)
    if viewed is not None and viewed.kind is kind:
        # `<@` is true for the same path and for the ones below it
        query = query.where(~_to_path(kind, viewed.value).bool_op("<@")(path))
    return query


def not_ignored(*, user_id: int, viewed: ListingFilter | None) -> ColumnElement[bool]:
    """
    Build the condition for posts that a user's ignored tags and domains don't hide.

    The user's own posts are never hidden. `viewed` is what the listing is filtered by.
    """
    # the paths are converted inside the subqueries so that Postgres does it once. outside, it can
    # convert all of them again for every post
    tags = _ignored_paths(FilterKind.TAG, user_id=user_id, viewed=viewed).scalar_subquery()
    domains = _ignored_paths(FilterKind.DOMAIN, user_id=user_id, viewed=viewed).scalar_subquery()
    return or_(
        Post.user_id == user_id,
        and_(
            # `~` is NOT. `<@ ANY` is true if a tag is ignored itself or is below an ignored one
            ~func.tag_paths(Post.tags).bool_op("<@")(any_(func.array(tags))),
            or_(
                # comparing a missing link gives NULL, which would hide every text post
                Post.link.is_(None),
                ~func.domain_path(func.link_host(Post.link)).bool_op("<@")(
                    any_(func.array(domains))
                ),
            ),
        ),
    )


async def listing_ignores_apply(
    session: AsyncSession, *, user_id: int, viewed: ListingFilter | None
) -> bool:
    """
    Check if any of a user's ignored tags and domains apply to a listing filtered by `viewed`.

    They can apply without hiding any of its posts.
    """
    return bool(
        await session.scalar(
            select(
                or_(
                    *(
                        _ignored_paths(kind, user_id=user_id, viewed=viewed).exists()
                        for kind in FilterKind
                    )
                )
            )
        )
    )
