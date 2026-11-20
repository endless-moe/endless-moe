"""Moderation log rows: recording and listing."""

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.mod_action import ModAction, ModActionEntry
from endless_moe.models.post import Post


class ModActionNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no moderation action {slug}")
        self.slug = slug


async def record_mod_action(
    session: AsyncSession,
    *,
    action: ModAction,
    actor_id: int,
    post_id: int | None = None,
    target_user_id: int | None = None,
    comment_id: int | None = None,
    post_log_entry_id: int | None = None,
    reason: str | None = None,
    details: dict[str, object] | None = None,
) -> ModActionEntry:
    """Insert a moderation log row; `id` and `slug` are set on the returned row."""
    return await insert_with_slug(
        session,
        ModActionEntry,
        action=action,
        actor_id=actor_id,
        post_id=post_id,
        target_user_id=target_user_id,
        comment_id=comment_id,
        post_log_entry_id=post_log_entry_id,
        reason=reason,
        details={} if details is None else details,
    )


async def list_mod_actions(
    session: AsyncSession,
    *,
    limit: int,
    actions: frozenset[ModAction] | None,
    after: str | None,
) -> tuple[list[ModActionEntry], str | None]:
    """
    Return up to `limit` rows, newest first, and the slug to pass as `after` for the next page
    (`None` on the last page).

    `actions` limits the rows to those actions; `None` means every action. `after` is a row's
    slug, case-insensitive: the page starts with the row ordered right after it, whether or
    not `actions` includes it. Ties on `created_at` break on `id`. Raises `ModActionNotFound`
    for an unknown `after`. Loads actor, target user, post with its group and author, the linked
    post log entry, and the comment.
    """
    # one extra row tells whether a next page exists
    query = (
        select(ModActionEntry)
        .options(
            joinedload(ModActionEntry.actor, innerjoin=True),
            joinedload(ModActionEntry.target_user),
            joinedload(ModActionEntry.post).options(
                joinedload(Post.group, innerjoin=True), joinedload(Post.user, innerjoin=True)
            ),
            joinedload(ModActionEntry.post_log_entry),
            joinedload(ModActionEntry.comment),
        )
        .order_by(ModActionEntry.created_at.desc(), ModActionEntry.id.desc())
        .limit(limit + 1)
    )
    if actions is not None:
        query = query.where(ModActionEntry.action.in_(sorted(actions)))
    if after is not None:
        slug = after.lower()
        cursor = None
        # as in data.posts.get_post
        if is_slug(slug):
            cursor = (
                await session.execute(
                    select(ModActionEntry.created_at, ModActionEntry.id).where(
                        ModActionEntry.slug == slug
                    )
                )
            ).one_or_none()
        if cursor is None:
            raise ModActionNotFound(after)
        query = query.where(
            tuple_(ModActionEntry.created_at, ModActionEntry.id)
            < tuple_(cursor.created_at, cursor.id)
        )

    rows = list(await session.scalars(query))
    if len(rows) > limit:
        return rows[:limit], rows[limit - 1].slug
    return rows, None
