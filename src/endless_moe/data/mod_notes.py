from datetime import datetime
from typing import Any, NamedTuple, cast

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.mod_note import ModNote, ModNoteType
from endless_moe.models.post import Post
from endless_moe.models.user import User


class ModNoteNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no user note {slug}")
        self.slug = slug


class ModNoteSummaryRow(NamedTuple):
    """A user's note count and their newest note."""

    total: int
    latest_type: str
    latest_text: str | None
    latest_at: datetime


async def create_mod_note(
    session: AsyncSession,
    *,
    user_id: int,
    author_id: int,
    note_type: ModNoteType,
    text: str | None,
    post_id: int | None,
    comment_id: int | None,
) -> ModNote:
    return await insert_with_slug(
        session,
        ModNote,
        user_id=user_id,
        author_id=author_id,
        type=note_type,
        text=text,
        post_id=post_id,
        comment_id=comment_id,
    )


async def list_mod_notes(session: AsyncSession, user_id: int) -> list[ModNote]:
    """
    List the notes about a user, newest first.

    Notes come with their author, comment, post and the post's group.
    """
    query = (
        select(ModNote)
        .where(ModNote.user_id == user_id)
        .options(
            joinedload(ModNote.author, innerjoin=True),
            joinedload(ModNote.post).joinedload(Post.group, innerjoin=True),
            joinedload(ModNote.comment),
        )
        .order_by(ModNote.created_at.desc(), ModNote.id.desc())
    )
    return list(await session.scalars(query))


async def lock_mod_note(session: AsyncSession, *, user_id: int, slug: str) -> ModNote | None:
    """
    Get a note and lock the row until the transaction ends.

    None if the note is about someone other than `user_id`.
    """
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = (
        select(ModNote).where(ModNote.user_id == user_id, ModNote.slug == slug).with_for_update()
    )
    return await session.scalar(query)


async def delete_mod_note(session: AsyncSession, note: ModNote) -> None:
    await session.delete(note)


async def summarize_mod_notes(
    session: AsyncSession, user_ids: set[int]
) -> dict[int, ModNoteSummaryRow]:
    """Summarize the notes about each user, keyed by user id. Users without any are left out."""
    if not user_ids:
        return {}
    # DISTINCT ON keeps each user's newest note. the count still covers all of them because window
    # functions run first
    query = (
        select(
            ModNote.user_id,
            func.count().over(partition_by=ModNote.user_id),
            ModNote.type,
            ModNote.text,
            ModNote.created_at,
        )
        .where(ModNote.user_id.in_(sorted(user_ids)))
        .ext(distinct_on(ModNote.user_id))
        .order_by(ModNote.user_id, ModNote.created_at.desc(), ModNote.id.desc())
    )
    rows = (await session.execute(query)).all()
    return {row[0]: ModNoteSummaryRow(row[1], row[2], row[3], row[4]) for row in rows}


async def purge_deleted_mod_notes(session: AsyncSession, *, before: datetime) -> int:
    """Delete notes about users who were deleted before `before` and return how many."""
    deleted_users = select(User.id).where(User.deleted_at < before)
    result = await session.execute(
        delete(ModNote)
        .where(ModNote.user_id.in_(deleted_users))
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
