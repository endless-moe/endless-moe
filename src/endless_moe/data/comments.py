"""Comments and the versions that edits save."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.posts import _RELATIONS
from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.cursors import TimeCursor
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
from endless_moe.models.comment_edit import CommentEdit
from endless_moe.models.post import Post
from endless_moe.models.user import User

# a listed comment's author, remover, and post with its group, author and remover
COMMENT_ENTRY_RELATIONS = (
    joinedload(Comment.user, innerjoin=True),
    joinedload(Comment.removed_by),
    joinedload(Comment.post, innerjoin=True).options(*_RELATIONS),
)


@dataclass(frozen=True)
class UserCommentPage:
    # newest first
    comments: list[Comment]
    # None on the last page
    next_after: TimeCursor | None
    # None on the first page
    prev_before: TimeCursor | None = None


class CommentNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no comment {slug}")
        self.slug = slug


async def create_comment(
    session: AsyncSession,
    *,
    post: Post,
    user_id: int,
    parent: Comment | None,
    text: str,
    tags: list[str],
) -> Comment:
    """Add a comment with its post and author loaded so it can be rendered."""
    comment = await insert_with_slug(
        session,
        Comment,
        post_id=post.id,
        user_id=user_id,
        parent_id=None if parent is None else parent.id,
        depth=0 if parent is None else parent.depth + 1,
        text=text,
        tags=tags,
    )
    set_committed_value(comment, "post", post)
    set_committed_value(comment, "user", await session.get(User, user_id))
    return comment


async def delete_user_comments(session: AsyncSession, *, user: User, at: datetime) -> set[int]:
    """Mark a user's comments as deleted and return the ids of the posts they were on."""
    result = await session.execute(
        update(Comment)
        .where(Comment.user_id == user.id, Comment.deleted_at.is_(None))
        .values(deleted_at=at)
        .returning(Comment.post_id)
    )
    return set(result.scalars())


async def purge_deleted_comments(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the content of comments deleted before `before` and return how many.

    The rows stay. Only purged comments have NULL text.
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
    Get a comment on `post`. `with_users` loads its author and remover.

    With `lock`, the row stays locked until the transaction ends. Its values are read again even if
    the session already had the comment.
    """
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = select(Comment).where(Comment.post_id == post.id, Comment.slug == slug)
    if with_users:
        query = query.options(
            joinedload(Comment.user, innerjoin=True), joinedload(Comment.removed_by)
        )
    if lock:
        # OF comments leaves the joined user rows unlocked. Postgres can't lock the nullable side of
        # the remover's outer join
        query = query.with_for_update(of=Comment).execution_options(populate_existing=True)
    return await session.scalar(query)


def add_comment_edit(session: AsyncSession, comment: Comment, *, at: datetime) -> None:
    """
    Save the current text and tags as a version replaced at `at`. Call before changing them.

    The comment can't be a purged one because those have no text.
    """
    session.add(
        CommentEdit(
            comment_id=comment.id, created_at=at, text=comment.text, tags=list(comment.tags)
        )
    )


async def list_comment_edits(session: AsyncSession, post: Post) -> dict[int, list[CommentEdit]]:
    """Map comment ids to their saved versions, newest first."""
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
    """Delete comment versions replaced before `before` and return how many."""
    result = await session.execute(
        delete(CommentEdit)
        .where(CommentEdit.created_at < before)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def list_comments(session: AsyncSession, post: Post) -> list[Comment]:
    """List every comment on a post, oldest first, including deleted and removed ones."""
    # inner join for the author: user_id is NOT NULL
    query = (
        select(Comment)
        .where(Comment.post_id == post.id)
        .options(joinedload(Comment.user, innerjoin=True), joinedload(Comment.removed_by))
        .order_by(Comment.created_at, Comment.id)
    )
    return list(await session.scalars(query))


async def list_user_comments(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
    include_hidden: bool,
) -> UserCommentPage:
    """
    List a page of a user's comments, newest first, with `COMMENT_ENTRY_RELATIONS` loaded.

    `include_hidden` adds removed comments and those an admin deleted. Comments the user deleted are
    always left out.

    Give only one of `after` and `before`. `after` lists older comments than its time and
    `before` lists the closest newer ones. Comments created at exactly that time are left out. If
    `limit` comments or fewer are newer than `before`, the first page is returned.
    """
    query = (
        select(Comment)
        .where(
            Comment.user_id == user_id,
            or_(Comment.deleted_at.is_(None), Comment.admin_deleted)
            if include_hidden
            else Comment.deleted_at.is_(None),
        )
        .options(*COMMENT_ENTRY_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if not include_hidden:
        query = query.where(Comment.removed_at.is_(None))
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(Comment.created_at > before.at).order_by(
            Comment.created_at.asc(), Comment.id.asc()
        )
        rows = list(await session.scalars(query))
        if len(rows) <= limit:
            return await list_user_comments(
                session,
                user_id=user_id,
                limit=limit,
                after=None,
                before=None,
                include_hidden=include_hidden,
            )
        shown = rows[:limit][::-1]
        return UserCommentPage(
            shown, TimeCursor(shown[-1].created_at), TimeCursor(shown[0].created_at)
        )
    query = query.order_by(Comment.created_at.desc(), Comment.id.desc())
    if after is not None:
        query = query.where(Comment.created_at < after.at)
    rows = list(await session.scalars(query))
    prev_before = TimeCursor(rows[0].created_at) if after is not None and rows else None
    if len(rows) > limit:
        return UserCommentPage(rows[:limit], TimeCursor(rows[limit - 1].created_at), prev_before)
    return UserCommentPage(rows, None, prev_before)
