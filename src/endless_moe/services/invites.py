"""
Invite operations: the settings page lists, generates, and revokes a user's codes; admins set
other users' allowances from the user page and see who invited whom.

Every method but the reads (`overview`, `invite_target`, `invite_tree`, `invitee_count`)
commits its own work; the invite and user primitives they call don't.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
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
    """Generating refused: the user's live codes already fill their allowance."""


@dataclass(frozen=True)
class InviteOverview:
    """A user's live codes, newest first, and how many more they may generate."""

    codes: list[InviteCode]
    # None for admins, who have no limit
    remaining: int | None


@dataclass(frozen=True)
class InviteTree:
    """Who invited `user` (`None` for an account made with the CLI) and whom they invited."""

    user: User
    inviter: User | None
    # with each one's registration time, newest first
    invitees: list[tuple[User, datetime]]


class InviteService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.expiry = timedelta(days=settings.invite_expiry_days)

    async def overview(self, user: Viewer) -> InviteOverview:
        """Return `user`'s live codes and remaining allowance; writes nothing."""
        codes = await list_live_invite_codes(self.session, user_id=user.id, expiry=self.expiry)
        if user.is_admin:
            return InviteOverview(codes, None)
        row = await get_user(self.session, user.id)
        # the row the Viewer was built from earlier in this request
        assert row is not None
        # an allowance lowered below the live count leaves those codes working
        return InviteOverview(codes, max(0, row.invites_available - len(codes)))

    async def generate(self, user: Viewer, origin: Origin) -> InviteCode:
        """
        Create and commit a code for `user`, raising `Banned` for a banned user and
        `NoInvitesLeft` if they're at their allowance.

        Locks the user's row first, so concurrent generates are checked one at a time against
        the locked row's admin flag and allowance. A refusal ends the transaction before
        raising, so the lock isn't held while the caller renders its error. Records an
        `invite_generated` audit event only when a code is created.
        """
        if user.banned:
            raise Banned
        locked = await lock_user(self.session, user.id)
        if not locked.is_admin:
            live = await count_live_invite_codes(
                self.session, user_id=locked.id, expiry=self.expiry
            )
            if live >= locked.invites_available:
                await self.session.rollback()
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

    async def revoke(self, user: Viewer, code: str, origin: Origin) -> None:
        """
        Delete `code` if `user` created it and it's unused, and commit; otherwise no-op.

        `code` is in stored form, from `lib.invite_codes.normalize_invite_code`. Records an
        `invite_revoked` audit event only when a code was deleted.
        """
        if await revoke_invite_code(self.session, user_id=user.id, code=code):
            record_audit_event(
                self.session,
                action=AuditAction.INVITE_REVOKED,
                origin=origin,
                actor_id=user.id,
                details={"code": code},
            )
        await self.session.commit()

    async def invite_target(self, username: str) -> User:
        """
        Return the user named `username` (case-insensitive) for the admin invites form; writes
        nothing. Raises `UserNotFound` if they don't exist.
        """
        target = await get_user_by_username(self.session, username, with_grants=True)
        if target is None:
            raise UserNotFound(username)
        return target

    async def invite_tree(self, actor: Viewer, username: str) -> InviteTree:
        """
        Return the invite tree of the user named `username` (case-insensitive); writes nothing.

        Raises `NotAllowed` unless `actor` is an admin, before the lookup, so a refusal doesn't
        confirm the user exists; then `UserNotFound` for an unknown or deleted user.
        """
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
        """
        Return how many accounts registered with `user`'s codes; writes nothing. Raises
        `NotAllowed` unless `actor` is an admin.
        """
        if not actor.is_admin:
            raise NotAllowed
        return await count_invitees(self.session, user.id)

    async def set_invites_available(
        self, *, actor: Viewer, username: str, value: int, origin: Origin
    ) -> User:
        """
        Set and commit `invites_available` on the user named `username`, returning them.

        The caller checks that the actor is an admin and that `value` is from 0 to
        `INVITES_AVAILABLE_MAX`. Raises `UserNotFound` if the target doesn't exist and
        `NotAllowed` if the target is an admin. Records an `invites_set` audit event, with `actor`
        as the actor, only when the value is set.
        """
        target = await lock_user_by_username(self.session, username, with_grants=True)
        if target is None:
            raise UserNotFound(username)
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
