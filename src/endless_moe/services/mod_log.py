"""The public log of each post and the moderation log."""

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
    Write the text that follows the actor's name in either log.

    `details` is empty if the entry was redacted or its post was purged. The text then leaves out
    the values.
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
        case ModAction.TAG_ADDED:
            return f'added the tag "{details.get("path", "")}"'
        case ModAction.TAG_EDITED:
            return f'edited the tag "{details.get("path", "")}"'
        case ModAction.TAG_RETIRED:
            return f'retired the tag "{details.get("path", "")}"'
        case ModAction.TAG_RESTORED:
            return f'restored the tag "{details.get("path", "")}"'
        case _:
            return action


@dataclass(frozen=True)
class LogEntry:
    """One line of the post log or the moderation log."""

    slug: str
    created_at: datetime
    action: str
    # None if the viewer can't see who did it, which is shown as "a moderator"
    actor: User | None
    # True if the actor wrote the post. always False in the mod log and when `actor` is None
    is_op: bool
    description: str
    # always None in the post log because it's public
    reason: str | None
    # the post log entry that admins can redact here. None if it can't be or already was. set for
    # every viewer so the template has to check for an admin
    redact_slug: str | None
    # always None in the post log. in the mod log it can be a removed post the viewer can't see, so
    # the template has to check before showing its title
    post: Post | None
    target_user: User | None
    comment: Comment | None = None
    # the conversation a ban started. None if the viewer can't read modmail
    conversation_slug: str | None = None


@dataclass(frozen=True)
class ModLogPage:
    entries: list[LogEntry]
    # None on the last page
    next_after: str | None
    # None on the first page
    prev_before: str | None = None


class ModLogService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def post_log(self, post: Post, viewer: Viewer | None) -> list[LogEntry]:
        """
        Get a post's log, newest first.

        Empty if the post is purged. Only admins can see the log of a deleted post. Entries about
        comments the viewer can't see are left out.

        Everyone can see who did an action in `NAMED_POST_LOG_ACTIONS`. For the rest it's only
        admins and mods with the grant for that action. The exception is an author distinguishing
        their own post or comment or moving their own post, which everyone can see.
        """
        if post.title is None or (
            post.deleted_at is not None and not (viewer is not None and viewer.is_admin)
        ):
            return []
        hidden = not post.visible_to(viewer)
        entries = []
        for row in await list_post_log(self.session, post.id):
            named_action = row.action in NAMED_POST_LOG_ACTIONS
            # these show the title and tags or name the author, which are hidden with the post
            if hidden and (named_action or row.action in AUTHOR_NAMED_POST_LOG_ACTIONS):
                continue
            comment = row.comment
            if comment is not None and not comment.visible_to(viewer):
                continue
            # post log actions have the same values in `ModAction`. None if the stored action no
            # longer exists, and then only admins see the actor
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
                    # on a post the viewer can't see, this would reveal the author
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
        List the moderation log, newest first. Mods only see the actions their grants cover.

        `after` and `before` are mod action slugs.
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
            # details of a public action are on its post log entry. a redaction instead links to the
            # entry it blanked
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
        Permanently erase the details of a post log entry.

        The caller has to check that `actor` is an admin.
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
