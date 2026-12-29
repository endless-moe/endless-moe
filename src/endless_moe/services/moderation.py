"""
Mod and admin actions on posts and comments.

Everything here goes in the mod log and audit log. The post log also gets every post action except
admin deletion. For comments it only gets distinguishing. Repeating an action that's already in
effect isn't logged.
"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.groups import GroupNotFound, get_group
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.post_log import record_post_log_entry
from endless_moe.data.posts import PostNotFound, get_post, refresh_post_activity
from endless_moe.data.reports import close_open_reports
from endless_moe.data.users import get_user
from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.comment import Comment
from endless_moe.models.mod_action import ModAction, validate_reason
from endless_moe.models.post import DistinguishedAs, Post
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.posts import PostingRestricted


class ModerationService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_post_removed(
        self, *, actor: Viewer, slug: str, removed: bool, reason: str, origin: Origin
    ) -> Post:
        """
        Remove or restore a post.

        Removing closes its reports and restoring doesn't reopen them.
        """
        if not actor.may(Grant.POST_REMOVE):
            raise NotAllowed(f"remove refused on post {slug}")
        normalized_reason = validate_reason(reason)
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if (post.removed_at is not None) == removed:
            return post
        if removed:
            now = datetime.now(UTC)
            post.removed_at = now
            post.removed_by_id = actor.id
            post.removal_reason = normalized_reason
            set_committed_value(post, "removed_by", await get_user(self.session, actor.id))
            await close_open_reports(
                self.session,
                post_id=post.id,
                outcome=ReportOutcome.REMOVED,
                closed_by_id=actor.id,
                at=now,
            )
        else:
            post.removed_at = None
            post.removed_by_id = None
            post.removal_reason = None
            set_committed_value(post, "removed_by", None)

        entry = await record_post_log_entry(
            self.session,
            action=PostLogAction.POST_REMOVED if removed else PostLogAction.POST_UNREMOVED,
            actor_id=actor.id,
            post_id=post.id,
        )
        action = await record_mod_action(
            self.session,
            action=ModAction.POST_REMOVED if removed else ModAction.POST_UNREMOVED,
            actor_id=actor.id,
            post_id=post.id,
            post_log_entry_id=entry.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.POST_REMOVED if removed else AuditAction.POST_UNREMOVED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return post

    async def set_comment_removed(
        self, *, actor: Viewer, post: Post, slug: str, removed: bool, reason: str, origin: Origin
    ) -> Comment:
        """
        Remove or restore a comment.

        Removing closes its reports and restoring doesn't reopen them.
        """
        if not actor.may(Grant.COMMENT_REMOVE):
            raise NotAllowed(f"remove refused on comment {slug}")
        normalized_reason = validate_reason(reason)
        comment = await get_comment(self.session, post, slug, lock=True, with_users=True)
        if comment is None or comment.deleted_at is not None:
            raise CommentNotFound(slug)
        if (comment.removed_at is not None) == removed:
            return comment
        if removed:
            now = datetime.now(UTC)
            comment.removed_at = now
            comment.removed_by_id = actor.id
            comment.removal_reason = normalized_reason
            set_committed_value(comment, "removed_by", await get_user(self.session, actor.id))
            await close_open_reports(
                self.session,
                comment_id=comment.id,
                outcome=ReportOutcome.REMOVED,
                closed_by_id=actor.id,
                at=now,
            )
        else:
            comment.removed_at = None
            comment.removed_by_id = None
            comment.removal_reason = None
            set_committed_value(comment, "removed_by", None)

        action = await record_mod_action(
            self.session,
            action=ModAction.COMMENT_REMOVED if removed else ModAction.COMMENT_UNREMOVED,
            actor_id=actor.id,
            post_id=post.id,
            comment_id=comment.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.COMMENT_REMOVED if removed else AuditAction.COMMENT_UNREMOVED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=comment.user_id,
            details={"mod_action_id": action.id},
        )
        await refresh_post_activity(self.session, {post.id})
        await self.session.commit()
        return comment

    async def set_post_locked(
        self, *, actor: Viewer, slug: str, locked: bool, reason: str, origin: Origin
    ) -> Post:
        """Lock or unlock a post's comments. Removed posts can be locked too."""
        if not actor.may(Grant.POST_LOCK):
            raise NotAllowed(f"lock refused on post {slug}")
        normalized_reason = validate_reason(reason)
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if (post.locked_at is not None) == locked:
            return post
        post.locked_at = datetime.now(UTC) if locked else None

        entry = await record_post_log_entry(
            self.session,
            action=PostLogAction.POST_LOCKED if locked else PostLogAction.POST_UNLOCKED,
            actor_id=actor.id,
            post_id=post.id,
        )
        action = await record_mod_action(
            self.session,
            action=ModAction.POST_LOCKED if locked else ModAction.POST_UNLOCKED,
            actor_id=actor.id,
            post_id=post.id,
            post_log_entry_id=entry.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.POST_LOCKED if locked else AuditAction.POST_UNLOCKED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return post

    async def set_comment_locked(
        self, *, actor: Viewer, post: Post, slug: str, locked: bool, reason: str, origin: Origin
    ) -> Comment:
        """Lock or unlock replies to a comment. Removed comments can be locked too."""
        if not actor.may(Grant.COMMENT_LOCK):
            raise NotAllowed(f"lock refused on comment {slug}")
        normalized_reason = validate_reason(reason)
        comment = await get_comment(self.session, post, slug, lock=True, with_users=True)
        if comment is None or comment.deleted_at is not None:
            raise CommentNotFound(slug)
        if (comment.locked_at is not None) == locked:
            return comment
        if locked:
            comment.locked_at = datetime.now(UTC)
            comment.lock_reason = normalized_reason
        else:
            comment.locked_at = None
            comment.lock_reason = None

        action = await record_mod_action(
            self.session,
            action=ModAction.COMMENT_LOCKED if locked else ModAction.COMMENT_UNLOCKED,
            actor_id=actor.id,
            post_id=post.id,
            comment_id=comment.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.COMMENT_LOCKED if locked else AuditAction.COMMENT_UNLOCKED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=comment.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return comment

    async def move_post(
        self, *, actor: Viewer, slug: str, group_path: str, reason: str, origin: Origin
    ) -> Post:
        """Move a post to another group. `actor` has to be allowed to post there."""
        if not actor.may(Grant.POST_MOVE):
            raise NotAllowed(f"move refused on post {slug}")
        normalized_reason = validate_reason(reason)
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None or not post.visible_to(actor):
            raise PostNotFound(slug)
        group = await get_group(self.session, group_path)
        if group is None:
            raise GroupNotFound(group_path)
        if group.id == post.group_id:
            return post
        if not group.may_post(actor):
            raise PostingRestricted(group.path)
        old_path = post.group.path
        # sets group_id on flush
        post.group = group

        entry = await record_post_log_entry(
            self.session,
            action=PostLogAction.POST_MOVED,
            actor_id=actor.id,
            post_id=post.id,
            details={"old": old_path, "new": group.path},
        )
        action = await record_mod_action(
            self.session,
            action=ModAction.POST_MOVED,
            actor_id=actor.id,
            post_id=post.id,
            post_log_entry_id=entry.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.POST_MOVED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return post

    async def set_post_distinguished(
        self,
        *,
        actor: Viewer,
        slug: str,
        distinguished_as: DistinguishedAs | None,
        origin: Origin,
    ) -> Post:
        """
        Distinguish a post, or undo it with None.

        Only the author can distinguish a post and only admins can use `admin`. Admins can undo
        anyone's. Switching between the two values means undoing it first.
        """
        distinguished = distinguished_as is not None
        if not actor.may(Grant.DISTINGUISH) or (
            distinguished_as == DistinguishedAs.ADMIN and not actor.is_admin
        ):
            raise NotAllowed(f"distinguish refused on post {slug}")
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if not (post.user_id == actor.id or (not distinguished and actor.is_admin)):
            raise NotAllowed(f"distinguish refused on post {slug}")
        if (post.distinguished_as is not None) == distinguished:
            return post
        # when undoing, log the value that was cleared
        value = distinguished_as if distinguished else post.distinguished_as
        post.distinguished_as = distinguished_as

        entry = await record_post_log_entry(
            self.session,
            action=PostLogAction.POST_DISTINGUISHED
            if distinguished
            else PostLogAction.POST_UNDISTINGUISHED,
            actor_id=actor.id,
            post_id=post.id,
            details={"as": value},
        )
        action = await record_mod_action(
            self.session,
            action=ModAction.POST_DISTINGUISHED
            if distinguished
            else ModAction.POST_UNDISTINGUISHED,
            actor_id=actor.id,
            post_id=post.id,
            post_log_entry_id=entry.id,
        )
        record_audit_event(
            self.session,
            action=AuditAction.POST_DISTINGUISHED
            if distinguished
            else AuditAction.POST_UNDISTINGUISHED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return post

    async def set_comment_distinguished(
        self,
        *,
        actor: Viewer,
        post: Post,
        slug: str,
        distinguished_as: DistinguishedAs | None,
        origin: Origin,
    ) -> Comment:
        """
        Distinguish a comment, or undo it with None.

        Only the author can distinguish a comment and only admins can use `admin`. Admins can undo
        anyone's. Switching between the two values means undoing it first.
        """
        distinguished = distinguished_as is not None
        if not actor.may(Grant.DISTINGUISH) or (
            distinguished_as == DistinguishedAs.ADMIN and not actor.is_admin
        ):
            raise NotAllowed(f"distinguish refused on comment {slug}")
        if post.deleted_at is not None:
            raise CommentNotFound(slug)
        comment = await get_comment(self.session, post, slug, lock=True, with_users=True)
        if comment is None or comment.deleted_at is not None:
            raise CommentNotFound(slug)
        if not (comment.user_id == actor.id or (not distinguished and actor.is_admin)):
            raise NotAllowed(f"distinguish refused on comment {slug}")
        if (comment.distinguished_as is not None) == distinguished:
            return comment
        # when undoing, log the value that was cleared
        value = distinguished_as if distinguished else comment.distinguished_as
        comment.distinguished_as = distinguished_as

        entry = await record_post_log_entry(
            self.session,
            action=PostLogAction.COMMENT_DISTINGUISHED
            if distinguished
            else PostLogAction.COMMENT_UNDISTINGUISHED,
            actor_id=actor.id,
            post_id=post.id,
            comment_id=comment.id,
            details={"as": value},
        )
        action = await record_mod_action(
            self.session,
            action=ModAction.COMMENT_DISTINGUISHED
            if distinguished
            else ModAction.COMMENT_UNDISTINGUISHED,
            actor_id=actor.id,
            post_id=post.id,
            comment_id=comment.id,
            post_log_entry_id=entry.id,
        )
        record_audit_event(
            self.session,
            action=AuditAction.COMMENT_DISTINGUISHED
            if distinguished
            else AuditAction.COMMENT_UNDISTINGUISHED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=comment.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return comment

    async def admin_delete_post(
        self, *, actor: Viewer, slug: str, reason: str, origin: Origin
    ) -> Post:
        """
        Delete someone else's post.

        Reports on it are closed but reports on its comments stay open.
        """
        if not actor.is_admin:
            raise NotAllowed(f"delete refused on post {slug}")
        normalized_reason = validate_reason(reason)
        post = await get_post(self.session, slug, lock=True)
        if post is None:
            raise PostNotFound(slug)
        if post.user_id == actor.id:
            raise NotAllowed(f"delete refused on own post {slug}")
        if post.deleted_at is not None:
            return post
        now = datetime.now(UTC)
        post.deleted_at = now
        post.admin_deleted = True
        await close_open_reports(
            self.session,
            post_id=post.id,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=actor.id,
            at=now,
        )

        action = await record_mod_action(
            self.session,
            action=ModAction.POST_DELETED,
            actor_id=actor.id,
            post_id=post.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.POST_DELETED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=post.user_id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return post

    async def admin_delete_comment(
        self, *, actor: Viewer, post: Post, slug: str, reason: str, origin: Origin
    ) -> Comment:
        """Delete someone else's comment and close its reports."""
        if not actor.is_admin:
            raise NotAllowed(f"delete refused on comment {slug}")
        normalized_reason = validate_reason(reason)
        comment = await get_comment(self.session, post, slug, lock=True, with_users=True)
        if comment is None:
            raise CommentNotFound(slug)
        if comment.user_id == actor.id:
            raise NotAllowed(f"delete refused on own comment {slug}")
        if comment.deleted_at is not None:
            return comment
        now = datetime.now(UTC)
        comment.deleted_at = now
        comment.admin_deleted = True
        await close_open_reports(
            self.session,
            comment_id=comment.id,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=actor.id,
            at=now,
        )

        action = await record_mod_action(
            self.session,
            action=ModAction.COMMENT_DELETED,
            actor_id=actor.id,
            post_id=post.id,
            comment_id=comment.id,
            reason=normalized_reason,
        )
        record_audit_event(
            self.session,
            action=AuditAction.COMMENT_DELETED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=comment.user_id,
            details={"mod_action_id": action.id},
        )
        await refresh_post_activity(self.session, {post.id})
        await self.session.commit()
        return comment
