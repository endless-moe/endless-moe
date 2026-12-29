"""Bans, ban history and the conversation that a ban starts."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.bans import banned_user_ids, create_ban, list_bans, lock_open_ban
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.conversations import (
    create_message,
    create_team_conversation,
    mark_team_read,
    team_conversation_slugs_for_bans,
)
from endless_moe.data.groups import list_group_paths
from endless_moe.data.invites import delete_unused_invite_codes
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.mod_notes import create_mod_note
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.data.user_grants import list_user_grants
from endless_moe.data.users import UserNotFound, get_user_by_username, lock_user_by_username
from endless_moe.errors import NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.ban import Ban, validate_ban_message
from endless_moe.models.comment import Comment
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.mod_action import ModAction, validate_reason
from endless_moe.models.mod_note import ModNoteType
from endless_moe.models.post import Post
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer

# only permanent bans can be longer
BAN_DAYS_MAX = 3650

BAN_SUBJECT = "Your account has been banned"


def ban_message_text(*, days: int | None, expires_at: datetime | None, message: str | None) -> str:
    """Write the first message of the conversation that a ban starts."""
    if days is None or expires_at is None:
        first = "Your account is banned permanently."
    else:
        until = expires_at.strftime("%Y-%m-%d %H:%M UTC")
        first = f"Your account is banned for {days} day{'' if days == 1 else 's'}, until {until}."
    blocks = [
        first,
        "While banned you can still read the site, edit and delete your own posts and comments,"
        " change your settings, and delete your account. You can't post, comment, report,"
        " create invite codes, or message other users.",
        "You can reply to this conversation to reach the moderators.",
    ]
    if message is not None:
        quoted = "\n".join(f"> {line}" for line in message.split("\n"))
        blocks += ["Message from the moderators:", quoted]
    return "\n\n".join(blocks)


class BanInvalid(Exception):
    """
    `errors` maps form fields to messages. `values` refills the form.

    `target` is the user being banned.
    """

    def __init__(self, target: User, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(errors)
        self.target = target
        self.values = values
        self.errors = errors


@dataclass(frozen=True)
class BanHistory:
    user: User
    active: Ban | None
    # every other ban, newest first. expired bans are here even if they were never lifted
    earlier: list[Ban]
    # slugs of the conversations the bans started, by ban id. empty if the viewer can't read modmail
    conversation_slugs: dict[int, str]


class BanService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _lock_target(self, actor: Viewer, username: str) -> User:
        """
        Get the user to ban or unban, locked so that concurrent bans wait for each other.

        Admins can't be banned or unbanned, and neither can the actor. Only admins can do it to
        someone whose grants let them ban users.
        """
        target = await lock_user_by_username(self.session, username)
        if target is None:
            raise UserNotFound(username)
        # checks the stored grants because they still count if the target is already banned, but
        # `Viewer.may` would be False
        if (
            target.is_admin
            or target.id == actor.id
            or (
                not actor.is_admin
                and await list_user_grants(self.session, target.id) & {Grant.USER_BAN, Grant.ALL}
            )
        ):
            # releases the lock
            await self.session.commit()
            raise NotAllowed(f"ban refused on user {username}")
        return target

    async def history(self, viewer: Viewer, username: str) -> BanHistory:
        if not viewer.may(Grant.USER_BAN):
            raise NotAllowed(f"bans refused on user {username}")
        user = await get_user_by_username(self.session, username)
        if user is None:
            raise UserNotFound(username)
        now = datetime.now(UTC)
        active = None
        earlier = []
        bans = await list_bans(self.session, user.id)
        for ban in bans:
            if active is None and ban.active_at(now):
                active = ban
            else:
                earlier.append(ban)
        slugs = (
            await team_conversation_slugs_for_bans(self.session, {ban.id for ban in bans})
            if viewer.may(Grant.MODMAIL)
            else {}
        )
        return BanHistory(user, active, earlier, slugs)

    async def ban(
        self,
        *,
        actor: Viewer,
        username: str,
        days: int | None,
        reason: str,
        message: str,
        post_slug: str | None,
        comment_slug: str | None,
        origin: Origin,
    ) -> Ban:
        """
        Ban a user, permanently if `days` is None. A ban they already have is replaced.

        `post_slug` and `comment_slug` are the item the ban was issued from, which has to be the
        user's own. A comment needs its post's slug too.

        This also deletes the user's unused invite codes, adds a mod note about the ban and starts
        a modmail conversation to tell the user.
        """
        if not actor.may(Grant.USER_BAN):
            raise NotAllowed(f"ban refused on user {username}")
        target = await self._lock_target(actor, username)
        post: Post | None = None
        comment: Comment | None = None
        try:
            if comment_slug is not None and post_slug is None:
                raise PostNotFound(comment_slug)
            if post_slug is not None:
                post = await get_post(self.session, post_slug)
                if post is None:
                    raise PostNotFound(post_slug)
                if comment_slug is not None:
                    comment = await get_comment(self.session, post, comment_slug, with_users=True)
                    if (
                        comment is None
                        or comment.user_id != target.id
                        or not comment.visible_to(actor)
                    ):
                        raise CommentNotFound(comment_slug)
                elif post.user_id != target.id or not post.visible_to(actor):
                    raise PostNotFound(post_slug)
            errors = {}
            try:
                normalized_reason = validate_reason(reason)
            except ValueError as error:
                errors["reason"] = str(error)
            try:
                normalized_message = validate_ban_message(message)
            except ValueError as error:
                errors["message"] = str(error)
            if errors:
                raise BanInvalid(target, {"reason": reason, "message": message}, errors)
        except PostNotFound, CommentNotFound, BanInvalid:
            # releases the lock
            await self.session.commit()
            raise

        now = datetime.now(UTC)
        replaced = False
        open_ban = await lock_open_ban(self.session, target.id)
        if open_ban is not None:
            # expired bans are lifted too because a user can only have one unlifted ban
            replaced = open_ban.active_at(now)
            open_ban.lifted_at = now
            open_ban.lifted_by_id = actor.id
        post_id = post.id if post is not None else None
        comment_id = comment.id if comment is not None else None
        expires_at = now + timedelta(days=days) if days is not None else None
        ban = await create_ban(
            self.session,
            user_id=target.id,
            banned_by_id=actor.id,
            expires_at=expires_at,
            reason=normalized_reason,
            message=normalized_message,
            post_id=post_id,
            comment_id=comment_id,
        )
        await delete_unused_invite_codes(self.session, user=target)
        duration = "Permanent" if days is None else f"{days} day{'' if days == 1 else 's'}"
        await create_mod_note(
            self.session,
            user_id=target.id,
            author_id=actor.id,
            note_type=ModNoteType.PERMABAN if days is None else ModNoteType.BAN,
            text=f"{duration}: {normalized_reason}" if normalized_reason else duration,
            post_id=post_id,
            comment_id=comment_id,
        )
        conversation = await create_team_conversation(
            self.session,
            user_id=target.id,
            creator_id=actor.id,
            subject=BAN_SUBJECT,
            state=TeamState.IN_PROGRESS,
            at=now,
            ban_id=ban.id,
        )
        message_text = ban_message_text(
            days=days, expires_at=expires_at, message=normalized_message
        )
        team_message = await create_message(
            self.session,
            conversation=conversation,
            author_id=actor.id,
            text=message_text,
            at=now,
            team_kind=TeamKind.TEAM,
        )
        team_message.text_html = render_markdown(
            message_text, team_message.markdown_id_prefix, await list_group_paths(self.session)
        )
        await mark_team_read(
            self.session, conversation_id=conversation.id, user_id=actor.id, at=now
        )
        record_audit_event(
            self.session,
            action=AuditAction.MODMAIL_SENT,
            origin=origin,
            actor_id=actor.id,
            target_user_id=target.id,
            details={"conversation_id": conversation.id, "kind": TeamKind.TEAM},
        )
        action = await record_mod_action(
            self.session,
            action=ModAction.USER_BANNED,
            actor_id=actor.id,
            target_user_id=target.id,
            post_id=post_id,
            comment_id=comment_id,
            reason=normalized_reason,
            details={"days": days, "replaced": replaced, "ban_id": ban.id},
        )
        record_audit_event(
            self.session,
            action=AuditAction.USER_BANNED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=target.id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return ban

    async def unban(self, *, actor: Viewer, username: str, reason: str, origin: Origin) -> None:
        """Lift a user's active ban, if they have one."""
        if not actor.may(Grant.USER_BAN):
            raise NotAllowed(f"unban refused on user {username}")
        normalized_reason = validate_reason(reason)
        target = await self._lock_target(actor, username)
        now = datetime.now(UTC)
        open_ban = await lock_open_ban(self.session, target.id)
        if open_ban is None or not open_ban.active_at(now):
            await self.session.commit()
            return
        open_ban.lifted_at = now
        open_ban.lifted_by_id = actor.id
        action = await record_mod_action(
            self.session,
            action=ModAction.USER_UNBANNED,
            actor_id=actor.id,
            target_user_id=target.id,
            reason=normalized_reason,
            details={},
        )
        record_audit_event(
            self.session,
            action=AuditAction.USER_UNBANNED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=target.id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()

    async def conversation_slug(self, viewer: Viewer) -> str | None:
        """
        Get the slug of the conversation that the viewer's own ban started.

        None if they aren't banned or the ban has no conversation.
        """
        ban = viewer.ban
        if ban is None:
            return None
        return (await team_conversation_slugs_for_bans(self.session, {ban.id})).get(ban.id)

    async def markers(self, viewer: Viewer | None, user_ids: set[int]) -> set[int]:
        """Get which of these users are banned. Empty if the viewer can't ban users."""
        if viewer is None or not viewer.may(Grant.USER_BAN):
            return set()
        return await banned_user_ids(self.session, user_ids, now=datetime.now(UTC))
