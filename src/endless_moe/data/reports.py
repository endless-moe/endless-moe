"""Reports and report reasons: reporting, closing, the queue's items, purge."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, Select, exists, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, joinedload, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.report import Report, ReportOutcome, ReportReason, ReportReasonChoice
from endless_moe.models.user import User

# the indexes that allow one open report per reporter and item
OPEN_REPORT_UNIQUE_INDEXES = frozenset(
    {"uq_reports_open_reporter_post", "uq_reports_open_reporter_comment"}
)


class ReportNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no report {slug}")
        self.slug = slug


class ReportReasonNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no report reason {slug}")
        self.slug = slug


@dataclass(frozen=True)
class OpenItem:
    """A post or comment with open reports, and its newest open report."""

    post_id: int | None
    comment_id: int | None
    latest_id: int
    latest_slug: str


async def list_reasons(
    session: AsyncSession, *, include_retired: bool, lock: bool = False
) -> list[ReportReason]:
    """
    Return the reasons by `position`; retired ones only with `include_retired`. With `lock`,
    their rows are locked until the transaction ends and reloaded.
    """
    query = select(ReportReason).order_by(ReportReason.position, ReportReason.id)
    if not include_retired:
        query = query.where(ReportReason.retired_at.is_(None))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(await session.scalars(query))


async def get_reason(
    session: AsyncSession, slug: str, *, lock: bool = False
) -> ReportReason | None:
    """
    Return the reason with `slug`, case-insensitively, retired or not. With `lock`, its row is
    locked until the transaction ends.
    """
    slug = slug.lower()
    # as in data.posts.get_post
    if not is_slug(slug):
        return None
    query = select(ReportReason).where(ReportReason.slug == slug)
    if lock:
        query = query.with_for_update()
    return await session.scalar(query)


async def create_reason(
    session: AsyncSession, *, label: str, description: str | None
) -> ReportReason:
    """
    Insert a reason after the last one; `id` and `slug` are set on the returned row.

    Every reason's row is locked first, until the transaction ends, so that concurrent adds
    and moves read the last position one at a time.
    """
    await session.execute(select(ReportReason.id).with_for_update())
    next_position = select(func.coalesce(func.max(ReportReason.position), 0) + 1).scalar_subquery()
    return await insert_with_slug(
        session, ReportReason, label=label, description=description, position=next_position
    )


async def create_report(
    session: AsyncSession,
    *,
    reporter_id: int,
    post_id: int | None,
    comment_id: int | None,
    text: str | None,
    reasons: list[ReportReason],
) -> Report:
    """
    Insert a report and a choice row per reason; `id`, `slug` and `reasons` are set on the
    returned row.

    Raises `IntegrityError` on one of `OPEN_REPORT_UNIQUE_INDEXES` if the reporter already has
    an open report on the item.
    """
    report = await insert_with_slug(
        session,
        Report,
        reporter_id=reporter_id,
        post_id=post_id,
        comment_id=comment_id,
        text=text,
    )
    if reasons:
        await session.execute(
            insert(ReportReasonChoice),
            [{"report_id": report.id, "reason_id": reason.id} for reason in reasons],
        )
    set_committed_value(report, "reasons", sorted(reasons, key=lambda reason: reason.position))
    return report


async def has_open_report(
    session: AsyncSession, *, reporter_id: int, post_id: int | None, comment_id: int | None
) -> bool:
    """Return whether user `reporter_id` has an open report on the post or the comment."""
    item = Report.post_id == post_id if post_id is not None else Report.comment_id == comment_id
    query = select(
        exists().where(Report.reporter_id == reporter_id, Report.closed_at.is_(None), item)
    )
    return bool(await session.scalar(query))


async def close_open_reports(
    session: AsyncSession,
    *,
    post_id: int | None = None,
    comment_id: int | None = None,
    outcome: ReportOutcome,
    closed_by_id: int | None,
    at: datetime,
) -> int:
    """Close the open reports on the post or the comment; return how many."""
    item = Report.post_id == post_id if post_id is not None else Report.comment_id == comment_id
    result = await session.execute(
        update(Report)
        .where(Report.closed_at.is_(None), item)
        .values(closed_at=at, outcome=outcome, closed_by_id=closed_by_id)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def close_reports_on_user_content(session: AsyncSession, *, user: User, at: datetime) -> None:
    """
    Close the open reports on `user`'s posts and comments not yet deleted as `DELETED`, with
    no closer. Call before marking that content deleted.
    """
    live_posts = select(Post.id).where(Post.user_id == user.id, Post.deleted_at.is_(None))
    live_comments = select(Comment.id).where(
        Comment.user_id == user.id, Comment.deleted_at.is_(None)
    )
    await session.execute(
        update(Report)
        .where(
            Report.closed_at.is_(None),
            or_(Report.post_id.in_(live_posts), Report.comment_id.in_(live_comments)),
        )
        .values(closed_at=at, outcome=ReportOutcome.DELETED)
        .execution_options(synchronize_session=False)
    )


def _open_items(*, see_removed_posts: bool, see_removed_comments: bool) -> Select[Any]:
    """
    Return a query for the items with open reports, each with its newest open report's id and
    slug; deleted items and, unless allowed, removed ones left out.
    """
    grouped = (
        select(Report.post_id, Report.comment_id, func.max(Report.id).label("latest_id"))
        .where(Report.closed_at.is_(None))
        .group_by(Report.post_id, Report.comment_id)
        .subquery()
    )
    latest = aliased(Report)
    # each item is a post or a comment, so the other side's outer join gives NULL columns
    query = (
        select(grouped.c.post_id, grouped.c.comment_id, grouped.c.latest_id, latest.slug)
        .join(latest, latest.id == grouped.c.latest_id)
        .outerjoin(Post, Post.id == grouped.c.post_id)
        .outerjoin(Comment, Comment.id == grouped.c.comment_id)
        .where(Post.deleted_at.is_(None), Comment.deleted_at.is_(None))
    )
    if not see_removed_posts:
        query = query.where(Post.removed_at.is_(None))
    if not see_removed_comments:
        query = query.where(Comment.removed_at.is_(None))
    return query


async def list_open_items(
    session: AsyncSession,
    *,
    see_removed_posts: bool,
    see_removed_comments: bool,
    limit: int,
    after_id: int | None,
    before_id: int | None,
) -> list[OpenItem]:
    """
    Return up to `limit` items with open reports, the one with the newest open report first.

    With `after_id`, only items whose newest open report's id is below it. With `before_id`,
    only items whose newest open report's id is above it: the `limit` nearest to it, still
    newest first. Deleted items are left out; so are removed posts unless
    `see_removed_posts`, and removed comments unless `see_removed_comments`. A comment's post
    doesn't affect it.
    """
    query = _open_items(
        see_removed_posts=see_removed_posts, see_removed_comments=see_removed_comments
    )
    latest_id = query.selected_columns.latest_id
    query = query.limit(limit)
    if after_id is not None:
        query = query.where(latest_id < after_id)
    if before_id is not None:
        # a `before_id` page reads upwards from its cursor, then is put back in display order
        query = query.where(latest_id > before_id).order_by(latest_id.asc())
    else:
        query = query.order_by(latest_id.desc())
    items = [
        OpenItem(post_id, comment_id, latest_id, latest_slug)
        for post_id, comment_id, latest_id, latest_slug in (await session.execute(query)).all()
    ]
    return items[::-1] if before_id is not None else items


async def count_open_items(
    session: AsyncSession, *, see_removed_posts: bool, see_removed_comments: bool
) -> int:
    """Return how many items `list_open_items` would list over every page."""
    items = _open_items(
        see_removed_posts=see_removed_posts, see_removed_comments=see_removed_comments
    ).subquery()
    return (await session.execute(select(func.count()).select_from(items))).scalar_one()


async def list_item_reports(session: AsyncSession, items: list[OpenItem]) -> list[Report]:
    """
    Return every report, open and closed, on `items`, newest first, with `reporter`, `reasons`,
    and `post` (group, author, remover) or `comment` (author, remover, and its post with group)
    loaded.
    """
    post_ids = sorted({item.post_id for item in items if item.post_id is not None})
    comment_ids = sorted({item.comment_id for item in items if item.comment_id is not None})
    if not post_ids and not comment_ids:
        return []
    query = (
        select(Report)
        .where(or_(Report.post_id.in_(post_ids), Report.comment_id.in_(comment_ids)))
        .options(
            joinedload(Report.reporter, innerjoin=True),
            selectinload(Report.reasons),
            joinedload(Report.post).options(
                joinedload(Post.group, innerjoin=True),
                joinedload(Post.user, innerjoin=True),
                joinedload(Post.removed_by),
            ),
            joinedload(Report.comment).options(
                joinedload(Comment.user, innerjoin=True),
                joinedload(Comment.removed_by),
                joinedload(Comment.post, innerjoin=True).joinedload(Post.group, innerjoin=True),
            ),
        )
        .order_by(Report.id.desc())
    )
    return list(await session.scalars(query))


async def list_post_reports(session: AsyncSession, post_id: int) -> list[Report]:
    """
    Return every report, open and closed, on post `post_id` and on its comments, newest first,
    with `reporter`, `reasons` and `comment` loaded.
    """
    post_comments = select(Comment.id).where(Comment.post_id == post_id)
    query = (
        select(Report)
        .where(or_(Report.post_id == post_id, Report.comment_id.in_(post_comments)))
        .options(
            joinedload(Report.reporter, innerjoin=True),
            selectinload(Report.reasons),
            joinedload(Report.comment),
        )
        .order_by(Report.id.desc())
    )
    return list(await session.scalars(query))


async def list_reports_for_posts(session: AsyncSession, post_ids: list[int]) -> list[Report]:
    """
    Return every report, open and closed, on the posts `post_ids` themselves (not their
    comments), newest first, with `reporter` and `reasons` loaded.
    """
    query = (
        select(Report)
        .where(Report.post_id.in_(post_ids))
        .options(joinedload(Report.reporter, innerjoin=True), selectinload(Report.reasons))
        .order_by(Report.id.desc())
    )
    return list(await session.scalars(query))


async def report_id_for_cursor(session: AsyncSession, slug: str) -> int | None:
    """Return the id of the report with `slug`, case-insensitively, open or closed."""
    slug = slug.lower()
    # as in data.posts.get_post
    if not is_slug(slug):
        return None
    return await session.scalar(select(Report.id).where(Report.slug == slug))


async def get_report(session: AsyncSession, slug: str, *, lock: bool = False) -> Report | None:
    """
    Return the report with `slug`, case-insensitively, with `reporter`, `reasons`, `post` with
    its group, and `comment` with its post and group loaded.

    With `lock`, the report's row is locked until the transaction ends, and the returned report
    has the row's current values even if the session already held it.
    """
    slug = slug.lower()
    # as in data.posts.get_post
    if not is_slug(slug):
        return None
    query = select(Report).where(Report.slug == slug)
    if lock:
        query = query.with_for_update(of=Report).execution_options(populate_existing=True)
    return await session.scalar(
        query.options(
            joinedload(Report.reporter, innerjoin=True),
            selectinload(Report.reasons),
            joinedload(Report.post).joinedload(Post.group, innerjoin=True),
            joinedload(Report.comment)
            .joinedload(Comment.post, innerjoin=True)
            .joinedload(Post.group, innerjoin=True),
        )
    )


async def blank_purged_report_text(session: AsyncSession) -> int:
    """Erase the text of reports on purged posts and comments; return how many."""
    # a purged post has a NULL title and a purged comment NULL text
    purged_posts = select(Post.id).where(Post.title.is_(None))
    purged_comments = select(Comment.id).where(Comment.text.is_(None))
    result = await session.execute(
        update(Report)
        .where(
            Report.text.is_not(None),
            or_(Report.post_id.in_(purged_posts), Report.comment_id.in_(purged_comments)),
        )
        .values(text=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
