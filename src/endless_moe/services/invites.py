"""Invite codes, how many each user can create and who invited whom."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.bans import banned_user_ids
from endless_moe.data.invites import (
    count_invitees,
    count_live_invite_codes,
    create_invite_code,
    get_inviter,
    list_invitees,
    list_live_invite_codes,
    revoke_invite_code,
)
from endless_moe.data.users import (
    UserNotFound,
    get_user,
    get_user_by_username,
    lock_user,
    lock_user_by_username,
)
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import InviteCode, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.viewer import Viewer

INVITES_AVAILABLE_MAX = 1000


class NoInvitesLeft(Exception):
    """The user already has as many live codes as their allowance."""


@dataclass(frozen=True)
class InviteOverview:
    # live codes, newest first
    codes: list[InviteCode]
    # how many more codes they can generate. None for admins because they have no limit
    remaining: int | None


@dataclass(frozen=True)
class InviteTree:
    user: User
    # None if the account was made with the CLI
    inviter: User | None
    # users who registered with this user's codes and when, newest first
    invitees: list[tuple[User, datetime]]


class InviteService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.expiry = timedelta(days=settings.invite_expiry_days)

    async def overview(self, viewer: Viewer) -> InviteOverview:
        codes = await list_live_invite_codes(self.session, user_id=viewer.id, expiry=self.expiry)
        if viewer.is_admin:
            return InviteOverview(codes, None)
        row = await get_user(self.session, viewer.id)
        # the row the Viewer was built from earlier in this request
        assert row is not None
        # lowering an allowance doesn't revoke codes so there can be more live ones than it allows
        return InviteOverview(codes, max(0, row.invites_available - len(codes)))

    async def generate(self, actor: Viewer, origin: Origin) -> InviteCode:
        """Create an invite code. Users other than admins are limited by their allowance."""
        if actor.banned:
            raise Banned
        # locked so concurrent requests are counted one at a time and can't exceed the allowance
        locked = await lock_user(self.session, actor.id)
        # checked again because a ban deletes unused codes while it holds this lock. a code created
        # after that would outlive the ban
        if await banned_user_ids(self.session, {locked.id}, now=datetime.now(UTC)):
            # releases the lock so it isn't held while the caller renders the error. a rollback
            # would too but it would also expire the tag list that the page uses
            await self.session.commit()
            raise Banned
        if not locked.is_admin:
            live = await count_live_invite_codes(
                self.session, user_id=locked.id, expiry=self.expiry
            )
            if live >= locked.invites_available:
                # releases the lock so it isn't held while the caller renders the error. a rollback
                # would too but it would also expire the tag list that the page uses
                await self.session.commit()
                raise NoInvitesLeft
        invite = await create_invite_code(self.session, user_id=locked.id)
        record_audit_event(
            self.session,
            action=AuditAction.INVITE_GENERATED,
            origin=origin,
            actor_id=locked.id,
            details={"code": invite.code},
        )
        await self.session.commit()
        return invite

    async def revoke(self, actor: Viewer, code: str, origin: Origin) -> None:
        """
        Delete one of the user's own unused codes. Any other code is ignored.

        The caller has to normalize `code` with `normalize_invite_code`.
        """
        if await revoke_invite_code(self.session, user_id=actor.id, code=code):
            record_audit_event(
                self.session,
                action=AuditAction.INVITE_REVOKED,
                origin=origin,
                actor_id=actor.id,
                details={"code": code},
            )
        await self.session.commit()

    async def invite_target(self, username: str) -> User:
        target = await get_user_by_username(self.session, username)
        if target is None:
            raise UserNotFound(username)
        return target

    async def invite_tree(self, actor: Viewer, username: str) -> InviteTree:
        # checked before the lookup so a refusal doesn't reveal whether the user exists
        if not actor.is_admin:
            raise NotAllowed
        target = await get_user_by_username(self.session, username)
        if target is None:
            raise UserNotFound(username)
        return InviteTree(
            target,
            await get_inviter(self.session, target.id),
            await list_invitees(self.session, target.id),
        )

    async def invitee_count(self, actor: Viewer, user: User) -> int:
        """Count the accounts registered with a user's codes. Only admins can see this."""
        if not actor.is_admin:
            raise NotAllowed
        return await count_invitees(self.session, user.id)

    async def set_invites_available(
        self, *, actor: Viewer, username: str, value: int, origin: Origin
    ) -> User:
        """
        Set a user's allowance, which their live codes count toward.

        The caller has to check that `actor` is an admin and that `value` is from 0 to
        `INVITES_AVAILABLE_MAX`.
        """
        target = await lock_user_by_username(self.session, username)
        if target is None:
            raise UserNotFound(username)
        # admins have no limit to set
        if target.is_admin:
            raise NotAllowed
        target.invites_available = value
        record_audit_event(
            self.session,
            action=AuditAction.INVITES_SET,
            origin=origin,
            actor_id=actor.id,
            target_user_id=target.id,
            details={"invites_available": value},
        )
        await self.session.commit()
        return target
