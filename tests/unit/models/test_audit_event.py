import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import AuditEvent, Base
from endless_moe.models.audit_event import ROUTINE_ACTIONS, AuditAction
from endless_moe.models.mod_action import ModAction


def _audit_events() -> Table:
    return Base.metadata.tables["audit_events"]


def _ddl() -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(CreateTable(_audit_events()).compile(dialect=dialect))


def test_table_name() -> None:
    assert AuditEvent.__tablename__ == "audit_events"


def test_routine_actions() -> None:
    assert {
        AuditAction.LOGIN,
        AuditAction.LOGIN_FAILED,
        AuditAction.LOGOUT,
        AuditAction.PASSWORD_RESET_REQUESTED,
        AuditAction.CONVERSATION_STARTED,
    } == ROUTINE_ACTIONS


def test_password_changed_action() -> None:
    assert AuditAction.PASSWORD_CHANGED.value == "password_changed"
    assert AuditAction.PASSWORD_CHANGED not in ROUTINE_ACTIONS


def test_conversation_started_action() -> None:
    assert AuditAction.CONVERSATION_STARTED.value == "conversation_started"
    assert AuditAction.CONVERSATION_STARTED in ROUTINE_ACTIONS


def test_modmail_sent_action() -> None:
    assert AuditAction.MODMAIL_SENT.value == "modmail_sent"
    assert AuditAction.MODMAIL_SENT not in ROUTINE_ACTIONS
    # it accompanies no `ModAction`
    assert "MODMAIL_SENT" not in ModAction.__members__


def test_report_submitted_action() -> None:
    assert AuditAction.REPORT_SUBMITTED.value == "report_submitted"
    assert AuditAction.REPORT_SUBMITTED not in ROUTINE_ACTIONS
    assert "REPORT_SUBMITTED" not in ModAction.__members__


@pytest.mark.parametrize(
    "action",
    [
        AuditAction.POST_TAGS_EDITED,
        AuditAction.POST_TITLE_EDITED,
        AuditAction.GRANT_ADDED,
        AuditAction.GRANT_REMOVED,
        AuditAction.LOG_REDACTED,
        AuditAction.POST_REMOVED,
        AuditAction.POST_UNREMOVED,
        AuditAction.POST_LOCKED,
        AuditAction.POST_UNLOCKED,
        AuditAction.COMMENT_REMOVED,
        AuditAction.COMMENT_UNREMOVED,
        AuditAction.COMMENT_LOCKED,
        AuditAction.COMMENT_UNLOCKED,
        AuditAction.POST_DELETED,
        AuditAction.COMMENT_DELETED,
        AuditAction.MOD_NOTE_ADDED,
        AuditAction.MOD_NOTE_DELETED,
        AuditAction.REPORTS_APPROVED,
        AuditAction.REPORT_REASON_ADDED,
        AuditAction.REPORT_REASON_EDITED,
        AuditAction.REPORT_REASON_RETIRED,
        AuditAction.REPORT_REASON_RESTORED,
        AuditAction.USER_BANNED,
        AuditAction.USER_UNBANNED,
        AuditAction.POST_DISTINGUISHED,
        AuditAction.POST_UNDISTINGUISHED,
        AuditAction.COMMENT_DISTINGUISHED,
        AuditAction.COMMENT_UNDISTINGUISHED,
        AuditAction.POST_MOVED,
    ],
)
def test_mod_actions(action: AuditAction) -> None:
    assert action.value == ModAction[action.name].value
    assert action not in ROUTINE_ACTIONS


def test_every_mod_action_has_audit_action() -> None:
    assert {action.value for action in ModAction} <= {action.value for action in AuditAction}


def test_column_types() -> None:
    ddl = _ddl()
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "details JSONB DEFAULT '{}' NOT NULL" in ddl
    assert "ip INET" in ddl


def test_nullability() -> None:
    columns = _audit_events().c
    assert not columns.action.nullable
    assert not columns.via.nullable
    for name in ("actor_id", "target_user_id", "ip", "user_agent", "attempted_username"):
        assert columns[name].nullable


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _audit_events().foreign_keys}
    assert set(keys) == {"actor_id", "target_user_id"}
    for key in keys.values():
        assert key.target_fullname == "users.id"
        assert key.ondelete == "RESTRICT"


def test_indexes() -> None:
    indexes = {i.name: [c.name for c in i.columns] for i in _audit_events().indexes}
    assert indexes == {
        "ix_audit_events_actor_id_created_at": ["actor_id", "created_at"],
        "ix_audit_events_target_user_id_created_at": ["target_user_id", "created_at"],
        "ix_audit_events_created_at": ["created_at"],
    }
