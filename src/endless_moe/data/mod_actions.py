"""Entries in the mod log."""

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
    before: str | None,
) -> tuple[list[ModActionEntry], str | None, str | None]:
    """
    List a page of mod log entries, newest first with ties ordered by id.

    Returns the entries, the `after` slug for the next page and the `before` slug for the previous
    page. The slugs are None on the last and first page.

    Entries come with their actor, target user, comment and post log entry. Posts have their group
    and author loaded. `actions` limits the page to those actions and None means every action.

    `after` and `before` are entry slugs. Give only one. The page starts right after the `after`
    entry or ends right before the `before` entry. That entry's own action doesn't have to be in
    `actions`. If `limit` entries or fewer come before the `before` entry, the first page is
    returned.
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
        .limit(limit + 1)
    )
    if actions is not None:
        query = query.where(ModActionEntry.action.in_(sorted(actions)))
    cursor_slug = before if before is not None else after
    if cursor_slug is not None:
        slug = cursor_slug.lower()
        cursor = None
        # skip the query when the input can't be a slug. Postgres rejects text containing NUL
        if is_slug(slug):
            cursor = (
                await session.execute(
                    select(ModActionEntry.created_at, ModActionEntry.id).where(
                        ModActionEntry.slug == slug
                    )
                )
            ).one_or_none()
        if cursor is None:
            raise ModActionNotFound(cursor_slug)
        position = tuple_(ModActionEntry.created_at, ModActionEntry.id)
        cursor_position = tuple_(cursor.created_at, cursor.id)
        query = query.where(
            position > cursor_position if before is not None else position < cursor_position
        )
    # a `before` page reads backwards from its cursor, then is put back in display order
    query = query.order_by(
        *(
            (ModActionEntry.created_at.asc(), ModActionEntry.id.asc())
            if before is not None
            else (ModActionEntry.created_at.desc(), ModActionEntry.id.desc())
        )
    )

    rows = list(await session.scalars(query))
    if before is not None:
        if len(rows) <= limit:
            return await list_mod_actions(
                session, limit=limit, actions=actions, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return shown, shown[-1].slug, shown[0].slug
    prev_before = rows[0].slug if after is not None and rows else None
    if len(rows) > limit:
        return rows[:limit], rows[limit - 1].slug, prev_before
    return rows, None, prev_before
