"""Reports, the report queue and report reasons."""

import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.conversations import team_conversation_slugs_for_reports
from endless_moe.data.groups import list_group_paths
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.reports import (
    OPEN_REPORT_UNIQUE_INDEXES,
    ReportNotFound,
    ReportReasonNotFound,
    close_open_reports,
    count_open_items,
    create_reason,
    create_report,
    get_reason,
    has_open_report,
    list_item_reports,
    list_open_items,
    list_post_reports,
    list_reasons,
    list_reports_for_posts,
    report_id_for_cursor,
)
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.comment import Comment
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post import Post
from endless_moe.models.report import (
    REASON_DESCRIPTION_MAX_LENGTH,
    REASON_LABEL_MAX_LENGTH,
    Report,
    ReportOutcome,
    ReportReason,
    validate_report_text,
)
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer

ALREADY_REPORTED = "You already reported this."
NEEDS_REASON_OR_TEXT = "Choose a reason or describe the problem."
REASON_UNAVAILABLE = "A chosen reason is no longer offered. Choose again."

REPORT_ENTRIES_PER_PAGE = 25

LABEL_BLANK = "Labels can't be blank."
LABEL_TOO_LONG = f"Labels may be at most {REASON_LABEL_MAX_LENGTH} characters."
LABEL_CONTROL = "Labels can't contain line breaks or control characters."
DESCRIPTION_TOO_LONG = f"Descriptions may be at most {REASON_DESCRIPTION_MAX_LENGTH} characters."
DESCRIPTION_CONTROL = "Descriptions can't contain line breaks or control characters."


class ReportInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, values: dict[str, str | list[str]], errors: dict[str, str]) -> None:
        super().__init__(f"report invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


class ReasonInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"reason invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


def _validate_reason(label: str, description: str) -> tuple[str, str | None]:
    label, description = label.strip(), description.strip()
    errors = {}
    if not label:
        errors["label"] = LABEL_BLANK
    elif len(label) > REASON_LABEL_MAX_LENGTH:
        errors["label"] = LABEL_TOO_LONG
    elif any(unicodedata.category(char) == "Cc" for char in label):
        errors["label"] = LABEL_CONTROL
    if len(description) > REASON_DESCRIPTION_MAX_LENGTH:
        errors["description"] = DESCRIPTION_TOO_LONG
    elif any(unicodedata.category(char) == "Cc" for char in description):
        errors["description"] = DESCRIPTION_CONTROL
    if errors:
        raise ReasonInvalid({"label": label, "description": description}, errors)
    return label, description or None


@dataclass(frozen=True)
class ReportView:
    slug: str
    created_at: datetime
    # reason labels in the order the report form lists them
    reasons: list[str]
    text: str | None
    # "a user" if the viewer can't see who reported it
    reporter_name: str
    # True if `reporter_name` is a real username
    reporter_linked: bool
    # a `ReportOutcome` or None while open
    outcome: str | None
    closed_at: datetime | None
    # modmail conversations with the reporter, oldest first
    reply_slugs: list[str]


@dataclass(frozen=True)
class QueueEntry:
    """A reported post or comment. Reports are newest first."""

    post: Post
    # None if the post itself was reported
    comment: Comment | None
    # False if a reported comment is on a post the viewer can't see
    post_visible: bool
    # None if the post has no text
    content_html: str | None
    open: list[ReportView]
    closed: list[ReportView]
    # each reason's label and its number of open reports, ordered like the report form
    reason_counts: list[tuple[str, int]]


@dataclass(frozen=True)
class ItemReports:
    """Reports on one post or comment, newest first."""

    open: list[ReportView]
    closed: list[ReportView]

    @property
    def total(self) -> int:
        return len(self.open) + len(self.closed)

    @property
    def open_count(self) -> int:
        return len(self.open)


@dataclass(frozen=True)
class QueuePage:
    entries: list[QueueEntry]
    # None on the last page
    next_after: str | None
    # None on the first page
    prev_before: str | None = None


def _report_view(report: Report, viewer: Viewer, reply_slugs: dict[int, list[str]]) -> ReportView:
    reporter = report.reporter
    # account deletion erases the username
    username = reporter.username if reporter.deleted_at is None else None
    if not (viewer.is_admin or report.reporter_revealed_at is not None):
        name, linked = "a user", False
    elif username is None:
        name, linked = "[deleted]", False
    else:
        name, linked = username, True
    return ReportView(
        slug=report.slug,
        created_at=report.created_at,
        reasons=[reason.label for reason in report.reasons],
        text=report.text,
        reporter_name=name,
        reporter_linked=linked,
        outcome=report.outcome,
        closed_at=report.closed_at,
        reply_slugs=reply_slugs.get(report.id, []),
    )


class ReportService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def form_reasons(self) -> list[ReportReason]:
        return await list_reasons(self.session, include_retired=False)

    async def submit(
        self,
        *,
        actor: Viewer,
        post_slug: str,
        comment_slug: str | None,
        reason_slugs: list[str],
        text: str,
        origin: Origin,
    ) -> Report:
        """
        Report a post or comment. Users can only have one open report per item.

        A comment can be reported even if its post is removed or deleted.
        """
        if actor.banned:
            raise Banned
        post_id: int | None = None
        comment_id: int | None = None
        # locked so the author can't delete it mid-report
        if comment_slug is None:
            post = await get_post(self.session, post_slug, lock=True)
            if post is None or post.deleted_at is not None or not post.visible_to(actor):
                raise PostNotFound(post_slug)
            if post.user_id == actor.id:
                raise NotAllowed(f"report refused on own post {post_slug}")
            post_id = post.id
        else:
            post = await get_post(self.session, post_slug)
            if post is None:
                raise PostNotFound(post_slug)
            comment = await get_comment(self.session, post, comment_slug, lock=True)
            if comment is None or comment.deleted_at is not None or not comment.visible_to(actor):
                raise CommentNotFound(comment_slug)
            if comment.user_id == actor.id:
                raise NotAllowed(f"report refused on own comment {comment_slug}")
            comment_id = comment.id

        limit_key = rate_limit_key("report", str(actor.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.report_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))

        offered = {reason.slug: reason for reason in await self.form_reasons()}
        # drops repeats but keeps the order
        chosen = list(dict.fromkeys(slug.lower() for slug in reason_slugs))
        reasons = [offered[slug] for slug in chosen if slug in offered]
        values: dict[str, str | list[str]] = {
            "text": text.strip(),
            "reasons": [reason.slug for reason in reasons],
        }
        errors = {}
        if len(reasons) < len(chosen):
            errors["form"] = REASON_UNAVAILABLE
        try:
            normalized_text = validate_report_text(text)
        except ValueError as error:
            errors["text"] = str(error)
            normalized_text = None
        if errors:
            raise ReportInvalid(values, errors)
        if not reasons and normalized_text is None:
            raise ReportInvalid(values, {"form": NEEDS_REASON_OR_TEXT})
        if await has_open_report(
            self.session, reporter_id=actor.id, post_id=post_id, comment_id=comment_id
        ):
            raise ReportInvalid(values, {"form": ALREADY_REPORTED})

        try:
            # savepoint because a full rollback would expire the user the page renders
            async with self.session.begin_nested():
                report = await create_report(
                    self.session,
                    reporter_id=actor.id,
                    post_id=post_id,
                    comment_id=comment_id,
                    text=normalized_text,
                    reasons=reasons,
                )
        except IntegrityError as error:
            # the user reported it twice at once. asyncpg's exception is at .orig.__cause__
            cause = getattr(error.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) not in OPEN_REPORT_UNIQUE_INDEXES:
                raise
            raise ReportInvalid(values, {"form": ALREADY_REPORTED}) from error
        record_audit_event(
            self.session,
            action=AuditAction.REPORT_SUBMITTED,
            origin=origin,
            actor_id=actor.id,
            details={"report_id": report.id},
        )
        await self.session.commit()
        # after the commit so failed attempts don't count
        await count_attempt(self.redis, limit_key)
        return report

    async def queue(self, viewer: Viewer, after: str | None, before: str | None) -> QueuePage:
        """
        List items with open reports, sorted by newest report.

        `after` and `before` are report slugs. A `before` page that reaches the start shows the full
        first page instead. Removed items are hidden from mods who can't remove that kind of item.
        """
        if not viewer.may(Grant.REPORTS):
            raise NotAllowed("report queue refused")
        after_id = before_id = None
        cursor = before if before is not None else after
        if cursor is not None:
            cursor_id = await report_id_for_cursor(self.session, cursor)
            if cursor_id is None:
                raise ReportNotFound(cursor)
            if before is not None:
                before_id = cursor_id
            else:
                after_id = cursor_id
        see_removed_posts = viewer.may(Grant.POST_REMOVE)
        see_removed_comments = viewer.may(Grant.COMMENT_REMOVE)
        # one extra to tell if there's another page
        items = await list_open_items(
            self.session,
            see_removed_posts=see_removed_posts,
            see_removed_comments=see_removed_comments,
            limit=REPORT_ENTRIES_PER_PAGE + 1,
            after_id=after_id,
            before_id=before_id,
        )
        if before_id is not None and len(items) <= REPORT_ENTRIES_PER_PAGE:
            # reached the start so show the full first page
            before_id = None
            items = await list_open_items(
                self.session,
                see_removed_posts=see_removed_posts,
                see_removed_comments=see_removed_comments,
                limit=REPORT_ENTRIES_PER_PAGE + 1,
                after_id=None,
                before_id=None,
            )
        next_after = prev_before = None
        if before_id is not None:
            # with `before`, the extra item comes first
            items = items[1:]
            prev_before = items[0].latest_slug
            next_after = items[-1].latest_slug
        else:
            if after_id is not None and items:
                prev_before = items[0].latest_slug
            if len(items) > REPORT_ENTRIES_PER_PAGE:
                items = items[:REPORT_ENTRIES_PER_PAGE]
                next_after = items[-1].latest_slug
        all_reports = await list_item_reports(self.session, items)
        by_item: dict[tuple[int | None, int | None], list[Report]] = {}
        for report in all_reports:
            by_item.setdefault((report.post_id, report.comment_id), []).append(report)
        reply_slugs = await team_conversation_slugs_for_reports(
            self.session, {report.id for report in all_reports}
        )

        group_paths: set[str] | None = None
        entries = []
        for item in items:
            reports = by_item[(item.post_id, item.comment_id)]
            comment = reports[0].comment
            post = comment.post if comment is not None else reports[0].post
            assert post is not None  # a report has a post or a comment
            text_owner: Post | Comment = comment if comment is not None else post
            content_html = text_owner.text_html
            if content_html is None and text_owner.text is not None:
                if group_paths is None:
                    group_paths = await list_group_paths(self.session)
                content_html = render_markdown(
                    text_owner.text, text_owner.markdown_id_prefix, group_paths
                )
            open_reports = [report for report in reports if report.closed_at is None]
            counts = Counter(reason.id for report in open_reports for reason in report.reasons)
            reasons = {reason.id: reason for report in open_reports for reason in report.reasons}
            ordered = sorted(reasons.values(), key=lambda reason: (reason.position, reason.id))
            entries.append(
                QueueEntry(
                    post=post,
                    comment=comment,
                    post_visible=post.visible_to(viewer),
                    content_html=content_html,
                    open=[_report_view(report, viewer, reply_slugs) for report in open_reports],
                    closed=[
                        _report_view(report, viewer, reply_slugs)
                        for report in reports
                        if report.closed_at is not None
                    ],
                    reason_counts=[(reason.label, counts[reason.id]) for reason in ordered],
                )
            )
        return QueuePage(entries, next_after, prev_before)

    async def open_count(self, viewer: Viewer) -> int:
        """Count the items in the queue across all pages."""
        return await count_open_items(
            self.session,
            see_removed_posts=viewer.may(Grant.POST_REMOVE),
            see_removed_comments=viewer.may(Grant.COMMENT_REMOVE),
        )

    async def item_reports(
        self, viewer: Viewer | None, post: Post, comments: list[Comment]
    ) -> dict[str, ItemReports]:
        """
        Get the reports on a post and its comments, keyed by "post" or the comment's slug.

        Empty for anyone who can't see reports. Items hidden from the viewer are skipped.
        """
        if viewer is None or not viewer.may(Grant.REPORTS):
            return {}
        keys: dict[int, str] = {
            comment.id: comment.slug for comment in comments if comment.visible_to(viewer)
        }
        post_visible = post.visible_to(viewer)
        by_key: dict[str, list[Report]] = {}
        for report in await list_post_reports(self.session, post.id):
            if report.comment_id is None:
                if not post_visible:
                    continue
                key = "post"
            elif report.comment_id in keys:
                key = keys[report.comment_id]
            else:
                continue
            by_key.setdefault(key, []).append(report)
        return await self._grouped(viewer, by_key)

    async def listing_reports(
        self, viewer: Viewer | None, posts: list[Post]
    ) -> dict[int, ItemReports]:
        """
        Get the reports on the posts in a listing, keyed by post id.

        Reports on their comments aren't included. Empty for anyone who can't see reports. Posts
        hidden from the viewer are skipped.
        """
        if viewer is None or not viewer.may(Grant.REPORTS):
            return {}
        visible = {post.id for post in posts if post.visible_to(viewer)}
        if not visible:
            return {}
        by_post: dict[int, list[Report]] = {}
        for report in await list_reports_for_posts(self.session, sorted(visible)):
            # always set because the query leaves out reports on comments
            assert report.post_id is not None
            by_post.setdefault(report.post_id, []).append(report)
        return await self._grouped(viewer, by_post)

    async def _grouped[K](
        self, viewer: Viewer, by_key: dict[K, list[Report]]
    ) -> dict[K, ItemReports]:
        reply_slugs = await team_conversation_slugs_for_reports(
            self.session, {report.id for reports in by_key.values() for report in reports}
        )
        return {
            key: ItemReports(
                open=[
                    _report_view(report, viewer, reply_slugs)
                    for report in reports
                    if report.closed_at is None
                ],
                closed=[
                    _report_view(report, viewer, reply_slugs)
                    for report in reports
                    if report.closed_at is not None
                ],
            )
            for key, reports in by_key.items()
        }

    async def approve(
        self, *, actor: Viewer, post_slug: str, comment_slug: str | None, origin: Origin
    ) -> tuple[Post, Comment | None]:
        """Close an item's open reports as approved."""
        if not actor.may(Grant.REPORTS):
            raise NotAllowed(f"approve refused on {comment_slug or post_slug}")
        post = await get_post(self.session, post_slug)
        if post is None:
            raise PostNotFound(post_slug)
        comment = None
        if comment_slug is None:
            if not post.visible_to(actor):
                raise PostNotFound(post_slug)
        else:
            comment = await get_comment(self.session, post, comment_slug)
            if comment is None or not comment.visible_to(actor):
                raise CommentNotFound(comment_slug)
        count = await close_open_reports(
            self.session,
            post_id=post.id if comment is None else None,
            comment_id=comment.id if comment is not None else None,
            outcome=ReportOutcome.APPROVED,
            closed_by_id=actor.id,
            at=datetime.now(UTC),
        )
        if count == 0:
            return post, comment
        action = await record_mod_action(
            self.session,
            action=ModAction.REPORTS_APPROVED,
            actor_id=actor.id,
            post_id=post.id,
            comment_id=comment.id if comment is not None else None,
            details={"count": count},
        )
        record_audit_event(
            self.session,
            action=AuditAction.REPORTS_APPROVED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=comment.user_id if comment is not None else post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return post, comment

    async def reasons(self, actor: Viewer) -> list[ReportReason]:
        """List every reason including retired ones."""
        if not actor.may(Grant.REPORT_REASONS):
            raise NotAllowed("report reasons refused")
        return await list_reasons(self.session, include_retired=True)

    async def _log_reason(
        self, actor: Viewer, action: ModAction, origin: Origin, details: dict[str, object]
    ) -> None:
        entry = await record_mod_action(
            self.session, action=action, actor_id=actor.id, details=details
        )
        record_audit_event(
            self.session,
            # these actions have the same value in both enums
            action=AuditAction(action.value),
            origin=origin,
            actor_id=actor.id,
            details={"mod_action_id": entry.id},
        )
        await self.session.commit()

    async def add_reason(
        self, *, actor: Viewer, label: str, description: str, origin: Origin
    ) -> ReportReason:
        """Add a reason at the end of the list."""
        if not actor.may(Grant.REPORT_REASONS):
            raise NotAllowed("report reason add refused")
        label, normalized_description = _validate_reason(label, description)
        reason = await create_reason(self.session, label=label, description=normalized_description)
        await self._log_reason(actor, ModAction.REPORT_REASON_ADDED, origin, {"label": label})
        return reason

    async def edit_reason(
        self, *, actor: Viewer, slug: str, label: str, description: str, origin: Origin
    ) -> ReportReason:
        if not actor.may(Grant.REPORT_REASONS):
            raise NotAllowed(f"report reason edit refused on {slug}")
        reason = await get_reason(self.session, slug, lock=True)
        if reason is None:
            raise ReportReasonNotFound(slug)
        label, normalized_description = _validate_reason(label, description)
        if label == reason.label and normalized_description == reason.description:
            return reason
        reason.label = label
        reason.description = normalized_description
        await self._log_reason(actor, ModAction.REPORT_REASON_EDITED, origin, {"label": label})
        return reason

    async def set_reason_retired(
        self, *, actor: Viewer, slug: str, retired: bool, origin: Origin
    ) -> ReportReason:
        """Hide a reason from the report form or bring it back."""
        if not actor.may(Grant.REPORT_REASONS):
            raise NotAllowed(f"report reason retire refused on {slug}")
        reason = await get_reason(self.session, slug, lock=True)
        if reason is None:
            raise ReportReasonNotFound(slug)
        if (reason.retired_at is not None) == retired:
            return reason
        reason.retired_at = datetime.now(UTC) if retired else None
        action = ModAction.REPORT_REASON_RETIRED if retired else ModAction.REPORT_REASON_RESTORED
        await self._log_reason(actor, action, origin, {"label": reason.label})
        return reason

    async def move_reason(self, *, actor: Viewer, slug: str, up: bool, origin: Origin) -> None:
        """Swap a reason with the one above or below it. Retired reasons count."""
        if not actor.may(Grant.REPORT_REASONS):
            raise NotAllowed(f"report reason move refused on {slug}")
        # locked so another move or add can't read stale positions
        reasons = await list_reasons(self.session, include_retired=True, lock=True)
        slug = slug.lower()
        index = next((i for i, reason in enumerate(reasons) if reason.slug == slug), None)
        if index is None:
            raise ReportReasonNotFound(slug)
        other = index - 1 if up else index + 1
        if not 0 <= other < len(reasons):
            return
        reason, neighbour = reasons[index], reasons[other]
        reason.position, neighbour.position = neighbour.position, reason.position
        await self._log_reason(
            actor,
            ModAction.REPORT_REASON_EDITED,
            origin,
            {"label": reason.label, "moved": "up" if up else "down"},
        )
