"""
Removing and restoring posts and comments by grant-holders: the operations the moderation routes
perform.
"""

from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.post_log import record_post_log_entry
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.comment import Comment
from endless_moe.models.mod_action import ModAction, validate_reason
from endless_moe.models.post import Post
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant


class ModerationService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_post_removed(
        self, *, actor: User, slug: str, removed: bool, reason: str, origin: Origin
    ) -> Post:
        """
        Remove or restore the post with `slug`; return it with its group, author and remover.

        Raises `NotAllowed` unless `actor` may remove posts, `ValueError` for an invalid
        `reason`, both before anything is read, and `PostNotFound` for an unknown or deleted
        post. A post already in the wanted state is returned as it is, with nothing written.
        Otherwise writes a post log entry, a `mod_actions` row linked to it holding `reason`,
        and an audit event naming that row.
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
            post.removed_at = datetime.now(UTC)
            post.removed_by_id = actor.id
            post.removal_reason = normalized_reason
            set_committed_value(post, "removed_by", actor)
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
        self, *, actor: User, post: Post, slug: str, removed: bool, reason: str, origin: Origin
    ) -> Comment:
        """
        Remove or restore the comment on `post` with `slug`; return it with its author and
        remover.

        Raises `NotAllowed` unless `actor` may remove comments, `ValueError` for an invalid
        `reason`, both before anything is read, and `CommentNotFound` for an unknown or
        deleted comment. A comment already in the wanted state is returned as it is, with
        nothing written. Otherwise writes a `mod_actions` row holding `reason` and an audit
        event naming that row; comment actions aren't in the post log.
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
            comment.removed_at = datetime.now(UTC)
            comment.removed_by_id = actor.id
            comment.removal_reason = normalized_reason
            set_committed_value(comment, "removed_by", actor)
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
        await self.session.commit()
        return comment
