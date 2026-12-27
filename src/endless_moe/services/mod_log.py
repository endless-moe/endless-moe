"""Reading the post log and the moderation log, and redacting post log entries."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.conversations import team_conversation_slugs_for_bans
from endless_moe.data.mod_actions import list_mod_actions, record_mod_action
from endless_moe.data.post_log import PostLogEntryNotFound, list_post_log, lock_post_log_entry
from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.comment import Comment
from endless_moe.models.mod_action import (
    MOD_LOG_GRANT,
    ModAction,
    may_view_mod_log,
    validate_reason,
)
from endless_moe.models.mod_note import MOD_NOTE_LABELS, ModNoteType
from endless_moe.models.post import DISTINGUISHED_AS_LABELS, DistinguishedAs, Post
from endless_moe.models.post_log import (
    AUTHOR_NAMED_POST_LOG_ACTIONS,
    COMMENT_DISTINGUISH_LOG_ACTIONS,
    NAMED_POST_LOG_ACTIONS,
    REDACTABLE_POST_LOG_ACTIONS,
    PostLogAction,
    PostLogEntry,
)
from endless_moe.models.user import User
from endless_moe.models.user_grant import GRANT_LABELS, Grant
from endless_moe.models.viewer import Viewer

MOD_LOG_PER_PAGE = 50


def _quoted_tags(tags: list[str]) -> str:
    return ", ".join(f"'{tag}'" for tag in tags)


def describe(action: str, details: dict[str, object], *, redacted: bool) -> str:
    """
    Return the log text for `action` with `details`, after the actor's name.

    Serves both logs: post log and moderation log actions share their strings. A tag or title
    action with `redacted` or empty `details` (redacted or purged) is described without values,
    and so is a move with empty `details` (purged).
    """
    match action:
        case PostLogAction.POST_TAGS_EDITED | PostLogAction.POST_TITLE_EDITED:
            what = "tags" if action == PostLogAction.POST_TAGS_EDITED else "title"
            if redacted:
                return f"changed the {what} (details removed by an admin)"
            if not details:
                return f"changed the {what}"
            if what == "title":
                return f'changed the title from "{details["old"]}" to "{details["new"]}"'
            old, new = cast(list[str], details["old"]), cast(list[str], details["new"])
            added = [tag for tag in new if tag not in old]
            removed = [tag for tag in old if tag not in new]
            parts = []
            if added:
                parts.append(f"added tag{'s' if len(added) > 1 else ''} {_quoted_tags(added)}")
            if removed:
                parts.append(
                    f"removed tag{'s' if len(removed) > 1 else ''} {_quoted_tags(removed)}"
                )
            return " and ".join(parts)
        case ModAction.GRANT_ADDED | ModAction.GRANT_REMOVED:
            grant = str(details.get("grant", ""))
            # a value no longer in Grant shows as stored
            label = GRANT_LABELS[Grant(grant)] if grant in Grant else grant
            verb = "gave" if action == ModAction.GRANT_ADDED else "took away"
            return f'{verb} the grant "{label}"'
        case ModAction.MOD_NOTE_ADDED | ModAction.MOD_NOTE_DELETED:
            note_type = str(details.get("type", ""))
            # a value no longer in ModNoteType shows as stored
            label = (
                MOD_NOTE_LABELS[ModNoteType(note_type)] if note_type in ModNoteType else note_type
            )
            verb = "added" if action == ModAction.MOD_NOTE_ADDED else "deleted"
            return f"{verb} a mod note ({label})"
        case ModAction.USER_BANNED:
            days = details.get("days")
            text = (
                "banned the user permanently"
                if days is None
                else f"banned the user for {days} day{'' if days == 1 else 's'}"
            )
            return f"{text} (replacing an earlier ban)" if details.get("replaced") else text
        case ModAction.USER_UNBANNED:
            return "unbanned the user"
        case ModAction.LOG_REDACTED:
            return "removed the details of a log entry"
        case ModAction.POST_REMOVED:
            return "removed the post"
        case ModAction.POST_UNREMOVED:
            return "restored the post"
        case ModAction.POST_LOCKED:
            return "locked the post"
        case ModAction.POST_UNLOCKED:
            return "unlocked the post"
        case ModAction.COMMENT_REMOVED:
            return "removed a comment"
        case ModAction.COMMENT_UNREMOVED:
            return "restored a comment"
        case ModAction.COMMENT_LOCKED:
            return "locked a comment"
        case ModAction.COMMENT_UNLOCKED:
            return "unlocked a comment"
        case ModAction.POST_MOVED:
            if not details:
                return "moved the post"
            return f"moved the post from ~{details['old']} to ~{details['new']}"
        case ModAction.POST_DELETED:
            return "deleted the post"
        case ModAction.COMMENT_DELETED:
            return "deleted a comment"
        case ModAction.POST_DISTINGUISHED | ModAction.COMMENT_DISTINGUISHED:
            what = "the post" if action == ModAction.POST_DISTINGUISHED else "a comment"
            if not details:
                return f"marked {what} as official"
            value = str(details.get("as", ""))
            # a value no longer in DistinguishedAs shows as stored
            label = (
                DISTINGUISHED_AS_LABELS[DistinguishedAs(value)]
                if value in DistinguishedAs
                else value
            )
            return f"marked {what} as official ({label})"
        case ModAction.POST_UNDISTINGUISHED:
            return "removed the official mark from the post"
        case ModAction.COMMENT_UNDISTINGUISHED:
            return "removed the official mark from a comment"
        case ModAction.REPORTS_APPROVED:
            count = details.get("count", 0)
            return f"approved; {count} report{'' if count == 1 else 's'} closed"
        case ModAction.REPORT_REASON_ADDED:
            return f'added the report reason "{details.get("label", "")}"'
        case ModAction.REPORT_REASON_EDITED:
            reason_label = details.get("label", "")
            if "moved" in details:
                return f'moved the report reason "{reason_label}" {details["moved"]}'
            return f'edited the report reason "{reason_label}"'
        case ModAction.REPORT_REASON_RETIRED:
            return f'retired the report reason "{details.get("label", "")}"'
        case ModAction.REPORT_REASON_RESTORED:
            return f'restored the report reason "{details.get("label", "")}"'
        case _:
            return action


@dataclass(frozen=True)
class LogEntry:
    """One line of the post log or the moderation log."""

    slug: str
    created_at: datetime
    action: str
    # None: shown as "a moderator", for a post log viewer without the action's grant
    actor: User | None
    # the actor wrote the post; only set in the post log, and never with an unnamed actor
    is_op: bool
    description: str
    # the moderator's reason; always None in the post log, which is public
    reason: str | None
    # the post log entry an admin may redact from this line; None once redacted
    redact_slug: str | None
    # the post acted on, when the viewer may see it; always None in the post log
    post: Post | None
    target_user: User | None
    # the comment acted on, for comment actions
    comment: Comment | None = None
    # the conversation a ban started, on a `user_banned` line for a holder of the modmail grant
    conversation_slug: str | None = None


@dataclass(frozen=True)
class ModLogPage:
    entries: list[LogEntry]
    # the `after` value for the next page; None on the last page
    next_after: str | None
    # the `before` value for the previous page; None on the first page
    prev_before: str | None = None


class ModLogService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def post_log(self, post: Post, viewer: Viewer | None) -> list[LogEntry]:
        """
        Return `post`'s log, newest first.

        Empty without a query when the post is purged, or deleted and `viewer` isn't an admin.
        The actor of an entry outside `NAMED_POST_LOG_ACTIONS` is `None` unless `viewer` is an
        admin or holds the action's grant (`MOD_LOG_GRANT`), or the entry is an
        `AUTHOR_NAMED_POST_LOG_ACTIONS` or `COMMENT_DISTINGUISH_LOG_ACTIONS` one by the author of
        the post or comment acted on. On a removed post `viewer` can't see,
        `NAMED_POST_LOG_ACTIONS` and `AUTHOR_NAMED_POST_LOG_ACTIONS` entries are left out: they
        hold the title and tags, or name the author. An entry about a comment `viewer` can't see
        is left out.
        """
        if post.title is None or (
            post.deleted_at is not None and not (viewer is not None and viewer.is_admin)
        ):
            return []
        hidden = not post.visible_to(viewer)
        entries = []
        for row in await list_post_log(self.session, post.id):
            named_action = row.action in NAMED_POST_LOG_ACTIONS
            if hidden and (named_action or row.action in AUTHOR_NAMED_POST_LOG_ACTIONS):
                continue
            comment = row.comment
            if comment is not None and not comment.visible_to(viewer):
                continue
            # post log actions share their strings with ModAction; None for a stored value no
            # longer in ModAction, whose actor only admins see
            grant = MOD_LOG_GRANT.get(cast(ModAction, row.action))
            item_author_id = comment.user_id if comment is not None else post.user_id
            named = (
                named_action
                or (
                    row.action in AUTHOR_NAMED_POST_LOG_ACTIONS | COMMENT_DISTINGUISH_LOG_ACTIONS
                    and row.actor_id == item_author_id
                )
                or (
                    viewer is not None
                    and (viewer.is_admin or (grant is not None and viewer.may(grant)))
                )
            )
            entries.append(
                LogEntry(
                    slug=row.slug,
                    created_at=row.created_at,
                    action=row.action,
                    actor=row.actor if named else None,
                    # not on a post `viewer` can't see: it would name the post's author
                    is_op=named and not hidden and row.actor_id == post.user_id,
                    description=describe(
                        row.action, row.details, redacted=row.redacted_at is not None
                    ),
                    reason=None,
                    redact_slug=row.slug
                    if row.action in REDACTABLE_POST_LOG_ACTIONS and row.redacted_at is None
                    else None,
                    post=None,
                    target_user=None,
                    comment=comment,
                )
            )
        return entries

    async def mod_log(self, viewer: Viewer, after: str | None, before: str | None) -> ModLogPage:
        """
        Return a page of the moderation log, newest first, starting after the row with slug
        `after` or ending before the row with slug `before`.

        Admins and holders of `Grant.ALL` see every action; others see the actions their
        grants show (`MOD_LOG_GRANT`); a banned viewer, none. Raises `NotAllowed` when that's
        none, and `ModActionNotFound` for an unknown `after` or `before`. An action with a post
        log entry is described from the entry's values; a redaction describes itself. A
        `user_banned` line carries the slug of the conversation the ban started, for a holder of
        `Grant.MODMAIL`.
        """
        if not may_view_mod_log(viewer):
            raise NotAllowed
        actions: frozenset[ModAction] | None = None
        if not viewer.may(Grant.ALL):
            actions = frozenset(
                action for action, grant in MOD_LOG_GRANT.items() if viewer.may(grant)
            )
        rows, next_slug, prev_slug = await list_mod_actions(
            self.session, limit=MOD_LOG_PER_PAGE, actions=actions, after=after, before=before
        )
        ban_ids = {
            ban_id
            for row in rows
            if row.action == ModAction.USER_BANNED
            and isinstance(ban_id := row.details.get("ban_id"), int)
        }
        conversation_slugs = (
            await team_conversation_slugs_for_bans(self.session, ban_ids)
            if ban_ids and viewer.may(Grant.MODMAIL)
            else {}
        )
        entries = []
        for row in rows:
            # a redaction's linked entry is the one it blanked, not its own description
            linked = row.post_log_entry if row.action != ModAction.LOG_REDACTED else None
            if linked is not None:
                description = describe(
                    row.action, linked.details, redacted=linked.redacted_at is not None
                )
                redact_slug = (
                    linked.slug
                    if linked.action in REDACTABLE_POST_LOG_ACTIONS and linked.redacted_at is None
                    else None
                )
            else:
                description = describe(row.action, row.details, redacted=False)
                redact_slug = None
            post = row.post
            # purged for everyone; deleted for all but admins
            if post is not None and (
                post.title is None or (post.deleted_at is not None and not viewer.is_admin)
            ):
                post = None
            entries.append(
                LogEntry(
                    slug=row.slug,
                    created_at=row.created_at,
                    action=row.action,
                    actor=row.actor,
                    is_op=False,
                    description=description,
                    reason=row.reason,
                    redact_slug=redact_slug,
                    post=post,
                    target_user=row.target_user,
                    comment=row.comment,
                    # only user_banned rows' ban ids were looked up
                    conversation_slug=conversation_slugs.get(cast(int, row.details.get("ban_id"))),
                )
            )
        return ModLogPage(entries, next_slug, prev_slug)

    async def redact(
        self, *, actor: Viewer, slug: str, reason: str, origin: Origin
    ) -> PostLogEntry:
        """
        Blank the values of the post log entry with `slug`; return it with its post loaded.

        The caller checks that `actor` is an admin. Raises `ValueError` for an invalid
        `reason`, before anything is written, and `PostLogEntryNotFound` for an unknown slug
        or an action outside `REDACTABLE_POST_LOG_ACTIONS`. Writes a `log_redacted` row
        holding `reason` and an audit event naming that row. An entry already redacted is
        returned as it is, with nothing written.
        """
        normalized_reason = validate_reason(reason)
        entry = await lock_post_log_entry(self.session, slug)
        if entry is None or entry.action not in REDACTABLE_POST_LOG_ACTIONS:
            raise PostLogEntryNotFound(slug)
        if entry.redacted_at is not None:
            return entry
        entry.details = {}
        entry.redacted_at = datetime.now(UTC)
        entry.redacted_by_id = actor.id
        action = await record_mod_action(
            self.session,
            action=ModAction.LOG_REDACTED,
            actor_id=actor.id,
            post_id=entry.post_id,
            post_log_entry_id=entry.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.LOG_REDACTED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=entry.post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return entry
