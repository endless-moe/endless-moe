"""Grant operations: admins set other users' grants from the user page."""

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.user_grants import replace_user_grants
from endless_moe.data.users import UserNotFound, get_user_by_username, lock_user_by_username
from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer


class GrantService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def set_grants(
        self, *, actor: Viewer, username: str, grants: set[Grant], origin: Origin
    ) -> User:
        """
        Make `grants` the site-wide grants of the user named `username`; return them with their
        grants and open ban loaded.

        The caller checks that `actor` is an admin. `Grant.ALL` among `grants` is stored alone.
        Raises `UserNotFound` if the target doesn't exist and `NotAllowed` if the target is an
        admin. Each grant added or removed gets a `mod_actions` row and an audit event naming
        that row; when the set is unchanged, nothing is written.
        """
        target = await lock_user_by_username(self.session, username, with_grants=True)
        if target is None:
            raise UserNotFound(username)
        if target.is_admin:
            raise NotAllowed
        if Grant.ALL in grants:
            grants = {Grant.ALL}
        added, removed = await replace_user_grants(
            self.session, user_id=target.id, grants=grants, granted_by_id=actor.id
        )
        if not added and not removed:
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
        # the rows replace_user_grants added aren't in target.grant_rows until reloaded
        reloaded = await get_user_by_username(self.session, username, with_grants=True)
        if reloaded is None:
            # deleted by a concurrent request since the commit
            raise UserNotFound(username)
        return reloaded
