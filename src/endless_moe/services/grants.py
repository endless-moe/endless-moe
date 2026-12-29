"""Users' grants and the moderator roster."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.bans import banned_user_ids
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.user_grants import (
    list_site_grant_holders,
    list_user_grants,
    replace_user_grants,
)
from endless_moe.data.users import UserNotFound, lock_user_by_username
from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user import User
from endless_moe.models.user_grant import GRANT_LABELS, Grant, role_label
from endless_moe.models.viewer import Viewer

# roster sections, in page order
_ROLE_ORDER = {"Admin": 0, "Moderator": 1, "Trusted user": 2}


@dataclass(frozen=True, slots=True)
class RosterEntry:
    user: User
    role: str
    # display labels. empty for admins and only the `Grant.ALL` label for anyone who holds that
    grants: list[str]
    banned: bool


class GrantService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_grants(
        self, *, actor: Viewer, username: str, grants: set[Grant], origin: Origin
    ) -> User:
        """
        Replace a user's site-wide grants and log each one that was added or removed.

        The caller has to check that `actor` is an admin.
        """
        # locked so a concurrent change waits instead of comparing against outdated grants
        target = await lock_user_by_username(self.session, username)
        if target is None:
            raise UserNotFound(username)
        # admins already have every grant
        if target.is_admin:
            raise NotAllowed
        if Grant.ALL in grants:
            grants = {Grant.ALL}
        added, removed = await replace_user_grants(
            self.session, user_id=target.id, grants=grants, granted_by_id=actor.id
        )
        if not added and not removed:
            # releases the lock. a rollback would too but it would also expire `target`
            await self.session.commit()
            return target
        changes = [(ModAction.GRANT_ADDED, AuditAction.GRANT_ADDED, grant) for grant in added] + [
            (ModAction.GRANT_REMOVED, AuditAction.GRANT_REMOVED, grant) for grant in removed
        ]
        for mod_action, audit_action, grant in changes:
            entry = await record_mod_action(
                self.session,
                action=mod_action,
                actor_id=actor.id,
                target_user_id=target.id,
                details={"grant": grant.value},
            )
            record_audit_event(
                self.session,
                action=audit_action,
                origin=origin,
                actor_id=actor.id,
                target_user_id=target.id,
                details={"mod_action_id": entry.id},
            )
        await self.session.commit()
        return target

    async def site_grants(self, user: User) -> frozenset[str]:
        return await list_user_grants(self.session, user.id)

    async def roster(self, viewer: Viewer) -> list[RosterEntry]:
        """
        List admins and users with site-wide grants, sorted by role and then username.

        Only admins can see the ones who are banned.
        """
        holders = await list_site_grant_holders(self.session)
        banned = await banned_user_ids(
            self.session, {user.id for user, _ in holders}, now=datetime.now(UTC)
        )
        keyed = []
        for user, grants in holders:
            if user.id in banned and not viewer.is_admin:
                continue
            role = role_label(is_admin=user.is_admin, grants=grants)
            # always set because the query leaves out deleted users and ones without a role
            assert role is not None and user.username is not None
            if user.is_admin:
                labels = []
            elif Grant.ALL in grants:
                labels = [GRANT_LABELS[Grant.ALL]]
            else:
                labels = [label for grant, label in GRANT_LABELS.items() if grant in grants]
            key = (_ROLE_ORDER[role], user.username.casefold())
            keyed.append((key, RosterEntry(user, role, labels, user.id in banned)))
        keyed.sort(key=lambda pair: pair[0])
        return [entry for _, entry in keyed]
