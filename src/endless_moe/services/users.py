"""
User deletion: the operation the delete-account route performs.

Failed attempts are rate limited per user, as each one checks the password.
"""

from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.bookmarks import delete_user_bookmarks
from endless_moe.data.comments import delete_user_comments
from endless_moe.data.conversations import delete_user_messages, delete_user_subjects
from endless_moe.data.email_confirmations import cancel_email_confirmation
from endless_moe.data.group_listing_defaults import delete_user_group_listing_defaults
from endless_moe.data.group_subscriptions import delete_user_group_subscriptions
from endless_moe.data.ignores import delete_user_ignores
from endless_moe.data.invites import delete_unused_invite_codes
from endless_moe.data.notifications import delete_user_notifications
from endless_moe.data.password_resets import cancel_password_reset
from endless_moe.data.post_visits import delete_user_post_visits
from endless_moe.data.posts import delete_user_posts, refresh_post_activity
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.reports import close_reports_on_user_content
from endless_moe.data.user_grants import delete_user_grants
from endless_moe.data.user_preferences import delete_user_preferences
from endless_moe.data.users import authenticate, lock_user
from endless_moe.lib.usernames import username_hash
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.reserved_username import RESERVED_REASON_DELETED, ReservedUsername
from endless_moe.models.viewer import Viewer

WRONG_USERNAME = "That isn't your username."
NO_CONTENT_CHOICE = "Choose what happens to your posts and comments."
NO_MESSAGES_CHOICE = "Choose what happens to your messages."
WRONG_PASSWORD = "Wrong password."


class UserDeletionInvalid(Exception):
    """Deletion refused; `errors` maps form field names to messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(f"user deletion invalid: {', '.join(errors)}")
        self.errors = errors


class UserService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def delete(
        self,
        *,
        actor: Viewer,
        password: str,
        username: str,
        delete_content: bool | None,
        delete_messages: bool | None,
        origin: Origin,
    ) -> None:
        """
        Delete `actor`'s account and commit; with `delete_content`, their posts and comments too;
        with `delete_messages`, their messages and the subjects of conversations they started.

        The username, case-insensitively, and the password must match. `delete_content` and
        `delete_messages` are None when no choice was made, which is refused; when
        `delete_content` is False, the content stays up and can never be deleted; when
        `delete_messages` is False, the messages stay readable by the other participant. Raises
        `UserDeletionInvalid` with every field error; the password is checked only once the other
        fields pass. Raises `RateLimited`, checking nothing, once the user has failed
        `reauth_failure_limit` password checks in the window, a count shared with the other
        settings forms that check the current password.

        The username's hash moves to `reserved_usernames`; the username, password, recovery
        email and its note, admin role, invites, unused invite codes, notifications,
        preferences, bookmarks, ignored posts and group subscriptions go, and so do any pending
        email confirmation and password reset. Deleting content closes its open reports as
        `deleted`, with no closer. Records an `account_deleted` audit event only when the account
        is deleted. The caller ends the login session.
        """
        failures = rate_limit_key("reauth-failure", str(actor.id))
        if await attempt_count(self.redis, failures) >= self.settings.reauth_failure_limit:
            raise RateLimited(await retry_after(self.redis, failures))

        # a logged-in user always has a username
        current_username = actor.username or ""
        errors = {}
        if username.strip().lower() != current_username.lower():
            errors["username"] = WRONG_USERNAME
        if delete_content is None:
            errors["content"] = NO_CONTENT_CHOICE
        if delete_messages is None:
            errors["messages"] = NO_MESSAGES_CHOICE
        if errors:
            raise UserDeletionInvalid(errors)
        if await authenticate(self.session, username=current_username, password=password) is None:
            await count_attempt(self.redis, failures)
            raise UserDeletionInvalid({"password": WRONG_PASSWORD})

        now = datetime.now(UTC)
        locked = await lock_user(self.session, actor.id)
        if locked.username is None:
            # deleted by a concurrent request since the password check
            return
        self.session.add(
            ReservedUsername(
                name_hash=username_hash(locked.username), reason=RESERVED_REASON_DELETED
            )
        )
        locked.username = None
        locked.password_hash = None
        locked.email_hash = None
        locked.email_note = None
        locked.is_admin = False
        locked.invites_available = 0
        locked.deleted_at = now
        # after every change above: these queries flush them, and ck_users_deleted_identity
        # needs username and deleted_at to change together
        await delete_user_grants(self.session, user_id=locked.id)
        await delete_user_preferences(self.session, user_id=locked.id)
        await delete_user_post_visits(self.session, user_id=locked.id)
        await delete_user_bookmarks(self.session, user_id=locked.id)
        await delete_user_ignores(self.session, user_id=locked.id)
        await delete_user_group_subscriptions(self.session, user_id=locked.id)
        await delete_user_group_listing_defaults(self.session, user_id=locked.id)
        await delete_unused_invite_codes(self.session, user=locked)
        await delete_user_notifications(self.session, recipient_id=locked.id)
        if delete_content:
            await close_reports_on_user_content(self.session, user=locked, at=now)
            post_ids = await delete_user_comments(self.session, user=locked, at=now)
            await refresh_post_activity(self.session, post_ids)
            await delete_user_posts(self.session, user=locked, at=now)
        if delete_messages:
            await delete_user_messages(self.session, user=locked, at=now)
            await delete_user_subjects(self.session, user=locked, at=now)
        record_audit_event(
            self.session,
            action=AuditAction.ACCOUNT_DELETED,
            origin=origin,
            actor_id=locked.id,
            details={"content_deleted": delete_content, "messages_deleted": delete_messages},
        )
        await self.session.commit()
        await cancel_email_confirmation(self.redis, locked.id)
        await cancel_password_reset(self.redis, locked.id)
