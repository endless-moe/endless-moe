"""
Comment creation, deletion, purging, and post page queries.

Also the versions edits save: adding, listing and purging them.
"""

from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
from endless_moe.models.comment_edit import CommentEdit
from endless_moe.models.post import Post
from endless_moe.models.user import User


class CommentNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no comment {slug}")
        self.slug = slug


async def create_comment(
    session: AsyncSession,
    *,
    post: Post,
    user: User,
    parent: Comment | None,
    text: str,
    tags: list[str],
) -> Comment:
    """Insert a comment; `post` and `user` are set on it as already loaded."""
    comment = await insert_with_slug(
        session,
        Comment,
        post_id=post.id,
        user_id=user.id,
        parent_id=None if parent is None else parent.id,
        text=text,
        tags=tags,
    )
    set_committed_value(comment, "post", post)
    set_committed_value(comment, "user", user)
    return comment


async def delete_user_comments(session: AsyncSession, *, user: User, at: datetime) -> None:
    """Mark every comment by `user` not already deleted as deleted at `at`."""
    await session.execute(
        update(Comment)
        .where(Comment.user_id == user.id, Comment.deleted_at.is_(None))
        .values(deleted_at=at)
    )


async def purge_deleted_comments(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the content and removal reason of comments deleted before `before` and not purged
    yet; return how many.

    The rows stay. Every live comment has text, so NULL text marks a purged one.
    """
    result = await session.execute(
        update(Comment)
        .where(Comment.deleted_at < before, Comment.text.is_not(None))
        .values(text=None, text_html=None, tags=[], removal_reason=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def get_comment(
    session: AsyncSession, post: Post, slug: str, *, lock: bool = False, with_users: bool = False
) -> Comment | None:
    """
    Return the comment on `post` with `slug`, case-insensitively; relations not loaded unless
    `with_users`, which loads the author and the remover, each with grants and open ban.

    With `lock`, the comment's row is locked until the transaction ends, and the returned
    comment has the row's current values even if the session already held it.
    """
    slug = slug.lower()
    # skips the query when the input can't be a slug, including input with NUL, which
    # Postgres rejects in text parameters
    if not is_slug(slug):
        return None
    query = select(Comment).where(Comment.post_id == post.id, Comment.slug == slug)
    if with_users:
        # with populate_existing, a user reloaded without grant_rows and open_ban would leave
        # them unloaded when that user is the current one
        query = query.options(
            joinedload(Comment.user, innerjoin=True).options(
                selectinload(User.grant_rows), selectinload(User.open_ban)
            ),
            joinedload(Comment.removed_by).options(
                selectinload(User.grant_rows), selectinload(User.open_ban)
            ),
        )
    if lock:
        # OF comments: the joined user rows stay unlocked, and Postgres can't lock the nullable
        # side of the remover's outer join
        query = query.with_for_update(of=Comment).execution_options(populate_existing=True)
    return await session.scalar(query)


def add_comment_edit(session: AsyncSession, comment: Comment, *, at: datetime) -> None:
    """
    Save `comment`'s current text and tags as a version replaced at `at`; call before changing.

    `comment` must not be purged: its text is NULL then.
    """
    session.add(
        CommentEdit(
            comment_id=comment.id, created_at=at, text=comment.text, tags=list(comment.tags)
        )
    )


async def list_comment_edits(session: AsyncSession, post: Post) -> dict[int, list[CommentEdit]]:
    """Return the saved versions of the comments on `post` by comment id, each newest first."""
    query = (
        select(CommentEdit)
        .join(Comment, Comment.id == CommentEdit.comment_id)
        .where(Comment.post_id == post.id)
        .order_by(CommentEdit.created_at.desc(), CommentEdit.id.desc())
    )
    edits: dict[int, list[CommentEdit]] = {}
    for edit in await session.scalars(query):
        edits.setdefault(edit.comment_id, []).append(edit)
    return edits


async def purge_comment_edits(session: AsyncSession, *, before: datetime) -> int:
    """Delete comment versions replaced before `before`; return how many."""
    result = await session.execute(
        delete(CommentEdit)
        .where(CommentEdit.created_at < before)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def list_comments(session: AsyncSession, post: Post) -> list[Comment]:
    """Return every comment on `post`, oldest first, with authors and removers loaded."""
    # inner join for the author: user_id is NOT NULL
    query = (
        select(Comment)
        .where(Comment.post_id == post.id)
        .options(joinedload(Comment.user, innerjoin=True), joinedload(Comment.removed_by))
        .order_by(Comment.created_at, Comment.id)
    )
    return list(await session.scalars(query))
