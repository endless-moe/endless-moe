from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data import audit_events as audit_events_module
from endless_moe.data import conversations as conversations_module
from endless_moe.data import mod_actions as mod_actions_module
from endless_moe.data import post_log as post_log_module
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, ModActionEntry, Post, PostLogEntry, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services import mod_log as mod_log_module
from endless_moe.services.mod_log import (
    MOD_LOG_PER_PAGE,
    LogEntry,
    ModLogPage,
    ModLogService,
    describe,
)

AT = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
ORIGIN = Origin("203.0.113.5", "UA")
AUTHOR = User(id=7, username="Author")
HOLDER = User(id=8, username="Holder")
ADMIN = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
ADMIN_USER = User(id=1, username="Admin", is_admin=True)
AUTHOR_VIEWER = Viewer(id=7, username="Author", is_admin=False, grants=frozenset(), ban=None)


def _user(*grants: Grant) -> Viewer:
    user = Viewer(id=9, username="Viewer", is_admin=False, grants=frozenset(grants), ban=None)
    return user


def _post(*, deleted: bool = False, purged: bool = False) -> Post:
    return Post(
        id=1,
        slug="abc123",
        title=None if purged else "A post",
        user_id=AUTHOR.id,
        deleted_at=AT if deleted or purged else None,
    )


def _log_row(
    *,
    slug: str = "ent111",
    action: str = "post_tags_edited",
    actor: User = HOLDER,
    details: dict[str, object] | None = None,
    redacted: bool = False,
    comment: Comment | None = None,
) -> PostLogEntry:
    return PostLogEntry(
        slug=slug,
        created_at=AT,
        action=action,
        actor_id=actor.id,
        actor=actor,
        post_id=1,
        comment_id=None if comment is None else comment.id,
        comment=comment,
        details={} if details is None else details,
        redacted_at=AT if redacted else None,
    )


def _mod_row(
    *,
    slug: str = "mod111",
    action: str = "post_tags_edited",
    reason: str | None = None,
    details: dict[str, object] | None = None,
    post: Post | None = None,
    target_user: User | None = None,
    entry: PostLogEntry | None = None,
    comment: Comment | None = None,
) -> ModActionEntry:
    return ModActionEntry(
        slug=slug,
        created_at=AT,
        action=action,
        actor=HOLDER,
        reason=reason,
        details={} if details is None else details,
        post=post,
        target_user=target_user,
        post_log_entry=entry,
        comment=comment,
    )


@pytest.fixture
def list_post_log(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(post_log_module.list_post_log, return_value=[])
    monkeypatch.setattr(mod_log_module, "list_post_log", mock)
    return mock


@pytest.fixture
def list_mod_actions(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(
        mod_actions_module.list_mod_actions, return_value=([], None, None)
    )
    monkeypatch.setattr(mod_log_module, "list_mod_actions", mock)
    return mock


@pytest.fixture
def slugs_for_bans(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(
        conversations_module.team_conversation_slugs_for_bans, return_value={}
    )
    monkeypatch.setattr(mod_log_module, "team_conversation_slugs_for_bans", mock)
    return mock


@pytest.fixture
def service(session: MagicMock) -> ModLogService:
    return ModLogService(cast(AsyncSession, session))


def test_describe_tag_added() -> None:
    details: dict[str, object] = {"old": ["news"], "new": ["news", "spoilers"]}
    assert describe("post_tags_edited", details, redacted=False) == "added tag 'spoilers'"


def test_describe_tags_added() -> None:
    details: dict[str, object] = {"old": [], "new": ["a", "b"]}
    assert describe("post_tags_edited", details, redacted=False) == "added tags 'a', 'b'"


def test_describe_tag_removed() -> None:
    details: dict[str, object] = {"old": ["a", "news"], "new": ["a"]}
    assert describe("post_tags_edited", details, redacted=False) == "removed tag 'news'"


def test_describe_tag_added_and_two_removed() -> None:
    details: dict[str, object] = {"old": ["a", "b", "c"], "new": ["c", "d"]}
    assert (
        describe("post_tags_edited", details, redacted=False)
        == "added tag 'd' and removed tags 'a', 'b'"
    )


def test_describe_title() -> None:
    details: dict[str, object] = {"old": "Old words", "new": "New words"}
    assert (
        describe("post_title_edited", details, redacted=False)
        == 'changed the title from "Old words" to "New words"'
    )


@pytest.mark.parametrize(
    ("action", "what"), [("post_tags_edited", "tags"), ("post_title_edited", "title")]
)
def test_describe_redacted(action: str, what: str) -> None:
    assert (
        describe(action, {}, redacted=True) == f"changed the {what} (details removed by an admin)"
    )


@pytest.mark.parametrize(
    ("action", "what"), [("post_tags_edited", "tags"), ("post_title_edited", "title")]
)
def test_describe_purged(action: str, what: str) -> None:
    assert describe(action, {}, redacted=False) == f"changed the {what}"


def test_describe_grant_added() -> None:
    details: dict[str, object] = {"grant": "post.edit_tags"}
    assert describe("grant_added", details, redacted=False) == 'gave the grant "Edit tags"'


def test_describe_grant_removed() -> None:
    details: dict[str, object] = {"grant": "all"}
    assert describe("grant_removed", details, redacted=False) == 'took away the grant "Everything"'


def test_describe_unknown_grant_value() -> None:
    details: dict[str, object] = {"grant": "post.retired"}
    assert describe("grant_added", details, redacted=False) == 'gave the grant "post.retired"'


def test_describe_mod_note_added() -> None:
    details: dict[str, object] = {"type": "spam_warning", "note_id": 5}
    assert describe("mod_note_added", details, redacted=False) == "added a mod note (Spam warning)"


def test_describe_mod_note_deleted() -> None:
    details: dict[str, object] = {"type": "general"}
    assert describe("mod_note_deleted", details, redacted=False) == "deleted a mod note (General)"


def test_describe_unknown_note_type() -> None:
    details: dict[str, object] = {"type": "retired_type"}
    assert (
        describe("mod_note_deleted", details, redacted=False) == "deleted a mod note (retired_type)"
    )


@pytest.mark.parametrize(
    ("action", "details", "description"),
    [
        (
            "user_banned",
            {"days": 7, "replaced": False, "ban_id": 5},
            "banned the user for 7 days",
        ),
        ("user_banned", {"days": 1, "replaced": False, "ban_id": 5}, "banned the user for 1 day"),
        (
            "user_banned",
            {"days": None, "replaced": False, "ban_id": 5},
            "banned the user permanently",
        ),
        (
            "user_banned",
            {"days": 30, "replaced": True, "ban_id": 5},
            "banned the user for 30 days (replacing an earlier ban)",
        ),
        (
            "user_banned",
            {"days": None, "replaced": True, "ban_id": 5},
            "banned the user permanently (replacing an earlier ban)",
        ),
        ("user_unbanned", {}, "unbanned the user"),
    ],
)
def test_describe_bans(action: str, details: dict[str, object], description: str) -> None:
    assert describe(action, details, redacted=False) == description


@pytest.mark.parametrize(
    ("count", "description"),
    [(3, "approved; 3 reports closed"), (1, "approved; 1 report closed")],
)
def test_describe_reports_approved(count: int, description: str) -> None:
    assert describe("reports_approved", {"count": count}, redacted=False) == description


@pytest.mark.parametrize(
    ("action", "details", "description"),
    [
        ("report_reason_added", {"label": "Spam"}, 'added the report reason "Spam"'),
        ("report_reason_edited", {"label": "Spam"}, 'edited the report reason "Spam"'),
        (
            "report_reason_edited",
            {"label": "Spam", "moved": "up"},
            'moved the report reason "Spam" up',
        ),
        (
            "report_reason_edited",
            {"label": "Spam", "moved": "down"},
            'moved the report reason "Spam" down',
        ),
        ("report_reason_retired", {"label": "Spam"}, 'retired the report reason "Spam"'),
        ("report_reason_restored", {"label": "Spam"}, 'restored the report reason "Spam"'),
    ],
)
def test_describe_report_reasons(action: str, details: dict[str, object], description: str) -> None:
    assert describe(action, details, redacted=False) == description


def test_describe_log_redacted() -> None:
    assert describe("log_redacted", {}, redacted=False) == "removed the details of a log entry"


@pytest.mark.parametrize(
    ("action", "description"),
    [
        ("post_removed", "removed the post"),
        ("post_unremoved", "restored the post"),
        ("post_locked", "locked the post"),
        ("post_unlocked", "unlocked the post"),
        ("comment_removed", "removed a comment"),
        ("comment_unremoved", "restored a comment"),
        ("comment_locked", "locked a comment"),
        ("comment_unlocked", "unlocked a comment"),
        ("post_deleted", "deleted the post"),
        ("comment_deleted", "deleted a comment"),
    ],
)
def test_describe_moderation(action: str, description: str) -> None:
    assert describe(action, {}, redacted=False) == description


def test_describe_unknown_action() -> None:
    assert describe("post_retired", {}, redacted=False) == "post_retired"


async def test_post_log_marks_op(service: ModLogService, list_post_log: MagicMock) -> None:
    details: dict[str, object] = {"old": "A", "new": "B"}
    list_post_log.return_value = [
        _log_row(slug="ent222", action="post_title_edited", actor=AUTHOR, details=details),
        _log_row(slug="ent111", details={"old": [], "new": ["spoilers"]}),
    ]
    post = _post()

    entries = await service.post_log(post, None)

    list_post_log.assert_awaited_once_with(service.session, 1)
    assert entries == [
        LogEntry(
            slug="ent222",
            created_at=AT,
            action="post_title_edited",
            actor=AUTHOR,
            is_op=True,
            description='changed the title from "A" to "B"',
            reason=None,
            redact_slug="ent222",
            post=None,
            target_user=None,
        ),
        LogEntry(
            slug="ent111",
            created_at=AT,
            action="post_tags_edited",
            actor=HOLDER,
            is_op=False,
            description="added tag 'spoilers'",
            reason=None,
            redact_slug="ent111",
            post=None,
            target_user=None,
        ),
    ]


@pytest.mark.parametrize("viewer", [None, AUTHOR_VIEWER, _user(Grant.ALL)])
async def test_post_log_hidden_for_deleted_post(
    service: ModLogService, list_post_log: MagicMock, viewer: Viewer | None
) -> None:
    assert await service.post_log(_post(deleted=True), viewer) == []
    list_post_log.assert_not_awaited()


async def test_post_log_admin_sees_deleted(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    list_post_log.return_value = [_log_row()]

    entries = await service.post_log(_post(deleted=True), ADMIN)

    assert [entry.slug for entry in entries] == ["ent111"]


async def test_post_log_purged_post(service: ModLogService, list_post_log: MagicMock) -> None:
    assert await service.post_log(_post(purged=True), ADMIN) == []
    list_post_log.assert_not_awaited()


async def test_post_log_deleted_actor(service: ModLogService, list_post_log: MagicMock) -> None:
    gone = User(id=5, username=None, deleted_at=AT)
    list_post_log.return_value = [_log_row(actor=gone)]

    entries = await service.post_log(_post(), None)

    assert entries[0].actor is gone


async def test_post_log_redact_slug(service: ModLogService, list_post_log: MagicMock) -> None:
    list_post_log.return_value = [
        _log_row(slug="ent222", redacted=True),
        _log_row(slug="ent111", details={"old": [], "new": ["a"]}),
    ]

    entries = await service.post_log(_post(), None)

    assert [entry.redact_slug for entry in entries] == [None, "ent111"]
    assert entries[0].description == "changed the tags (details removed by an admin)"


async def test_mod_log_admin(service: ModLogService, list_mod_actions: MagicMock) -> None:
    page = await service.mod_log(ADMIN, None, None)

    assert page == ModLogPage([], None, None)
    list_mod_actions.assert_awaited_once_with(
        service.session, limit=MOD_LOG_PER_PAGE, actions=None, after=None, before=None
    )


async def test_mod_log_all_grant(service: ModLogService, list_mod_actions: MagicMock) -> None:
    await service.mod_log(_user(Grant.ALL), None, None)

    assert list_mod_actions.await_args.kwargs["actions"] is None


@pytest.mark.parametrize(
    ("grants", "actions"),
    [
        ((Grant.EDIT_TITLE,), {ModAction.POST_TITLE_EDITED}),
        ((Grant.EDIT_TAGS,), {ModAction.POST_TAGS_EDITED}),
        ((Grant.POST_MOVE,), {ModAction.POST_MOVED}),
        (
            (Grant.EDIT_TAGS, Grant.EDIT_TITLE),
            {ModAction.POST_TAGS_EDITED, ModAction.POST_TITLE_EDITED},
        ),
    ],
)
async def test_mod_log_filters_by_grant(
    service: ModLogService,
    list_mod_actions: MagicMock,
    grants: tuple[Grant, ...],
    actions: set[ModAction],
) -> None:
    await service.mod_log(_user(*grants), None, None)

    assert list_mod_actions.await_args.kwargs["actions"] == frozenset(actions)


async def test_mod_log_admin_deletions_need_all(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    await service.mod_log(_user(*(grant for grant in Grant if grant != Grant.ALL)), None, None)

    actions = list_mod_actions.await_args.kwargs["actions"]
    assert ModAction.POST_REMOVED in actions
    assert ModAction.POST_DELETED not in actions
    assert ModAction.COMMENT_DELETED not in actions


async def test_mod_log_no_grants(service: ModLogService, list_mod_actions: MagicMock) -> None:
    with pytest.raises(NotAllowed):
        await service.mod_log(_user(), None, None)
    list_mod_actions.assert_not_awaited()


@pytest.mark.parametrize("is_admin", [False, True])
async def test_mod_log_banned_holder(
    service: ModLogService, list_mod_actions: MagicMock, is_admin: bool
) -> None:
    viewer = replace(
        _user(Grant.ALL, Grant.EDIT_TAGS), is_admin=is_admin, ban=ViewerBan(id=1, expires_at=None)
    )

    with pytest.raises(NotAllowed):
        await service.mod_log(viewer, None, None)
    list_mod_actions.assert_not_awaited()


async def test_mod_log_reads_entry_values(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    post = _post()
    entry = _log_row(slug="ent111", details={"old": ["news"], "new": []})
    redacted = _log_row(slug="ent222", action="post_title_edited", redacted=True)
    list_mod_actions.return_value = (
        [
            _mod_row(slug="mod111", reason="Spoilers", post=post, entry=entry, target_user=AUTHOR),
            _mod_row(
                slug="mod222",
                action="post_title_edited",
                reason="Typo",
                post=post,
                entry=redacted,
            ),
        ],
        "mod222",
        None,
    )

    page = await service.mod_log(ADMIN, None, None)

    assert page.next_after == "mod222"
    first, second = page.entries
    assert first == LogEntry(
        slug="mod111",
        created_at=AT,
        action="post_tags_edited",
        actor=HOLDER,
        is_op=False,
        description="removed tag 'news'",
        reason="Spoilers",
        redact_slug="ent111",
        post=post,
        target_user=AUTHOR,
    )
    # the reason is the moderator's, on the row itself, and stays after redaction
    assert second.description == "changed the title (details removed by an admin)"
    assert second.reason == "Typo"
    assert second.redact_slug is None


async def test_mod_log_grant_row(service: ModLogService, list_mod_actions: MagicMock) -> None:
    list_mod_actions.return_value = (
        [_mod_row(action="grant_added", details={"grant": "all"}, target_user=AUTHOR)],
        None,
        None,
    )

    page = await service.mod_log(ADMIN, None, None)

    assert page.entries[0].description == 'gave the grant "Everything"'
    assert page.entries[0].target_user is AUTHOR
    assert page.entries[0].redact_slug is None


def _ban_rows() -> list[ModActionEntry]:
    return [
        _mod_row(slug="mod333", action="user_unbanned", target_user=AUTHOR),
        _mod_row(
            slug="mod222",
            action="user_banned",
            details={"days": 7, "replaced": True, "ban_id": 52},
            target_user=AUTHOR,
        ),
        _mod_row(
            slug="mod111",
            action="user_banned",
            details={"days": None, "replaced": False, "ban_id": 51},
            target_user=AUTHOR,
        ),
    ]


async def test_mod_log_ban_conversation_slug(
    service: ModLogService,
    session: MagicMock,
    list_mod_actions: MagicMock,
    slugs_for_bans: MagicMock,
) -> None:
    list_mod_actions.return_value = (_ban_rows(), None, None)
    # ban 51 has no conversation
    slugs_for_bans.return_value = {52: "convaaaa"}

    page = await service.mod_log(_user(Grant.USER_BAN, Grant.MODMAIL), None, None)

    slugs_for_bans.assert_awaited_once_with(session, {51, 52})
    assert [entry.conversation_slug for entry in page.entries] == [None, "convaaaa", None]


async def test_mod_log_ban_link_needs_modmail(
    service: ModLogService, list_mod_actions: MagicMock, slugs_for_bans: MagicMock
) -> None:
    list_mod_actions.return_value = (_ban_rows(), None, None)

    page = await service.mod_log(_user(Grant.USER_BAN), None, None)

    slugs_for_bans.assert_not_awaited()
    assert [entry.conversation_slug for entry in page.entries] == [None, None, None]


async def test_mod_log_no_bans_no_lookup(
    service: ModLogService, list_mod_actions: MagicMock, slugs_for_bans: MagicMock
) -> None:
    list_mod_actions.return_value = (
        [_mod_row(action="grant_added", details={"grant": "all"}, target_user=AUTHOR)],
        None,
        None,
    )

    page = await service.mod_log(_user(Grant.ALL), None, None)

    slugs_for_bans.assert_not_awaited()
    assert page.entries[0].conversation_slug is None


async def test_mod_log_redaction_row(service: ModLogService, list_mod_actions: MagicMock) -> None:
    blanked = _log_row(redacted=True)
    list_mod_actions.return_value = (
        [_mod_row(action="log_redacted", reason="Doxxing", post=_post(), entry=blanked)],
        None,
        None,
    )

    page = await service.mod_log(ADMIN, None, None)

    assert page.entries[0].description == "removed the details of a log entry"
    assert page.entries[0].reason == "Doxxing"
    assert page.entries[0].redact_slug is None


async def test_mod_log_hides_deleted_post_from_non_admin(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    post = _post(deleted=True)
    list_mod_actions.return_value = ([_mod_row(post=post, entry=_log_row())], None, None)

    hidden = await service.mod_log(_user(Grant.ALL), None, None)
    shown = await service.mod_log(ADMIN, None, None)

    assert hidden.entries[0].post is None
    assert shown.entries[0].post is post


async def test_mod_log_hides_purged_post(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    list_mod_actions.return_value = (
        [_mod_row(post=_post(purged=True), entry=_log_row())],
        None,
        None,
    )

    page = await service.mod_log(ADMIN, None, None)

    assert page.entries[0].post is None
    assert page.entries[0].description == "changed the tags"


async def test_mod_log_cursor_passthrough(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    list_mod_actions.side_effect = mod_actions_module.ModActionNotFound("nope00")

    with pytest.raises(mod_actions_module.ModActionNotFound):
        await service.mod_log(ADMIN, "nope00", None)
    assert list_mod_actions.await_args.kwargs["after"] == "nope00"


async def test_mod_log_before(service: ModLogService, list_mod_actions: MagicMock) -> None:
    list_mod_actions.return_value = ([_mod_row(slug="mod111")], "mod111", "mod111")

    page = await service.mod_log(ADMIN, None, "mod000")

    assert (page.next_after, page.prev_before) == ("mod111", "mod111")
    list_mod_actions.assert_awaited_once_with(
        service.session, limit=MOD_LOG_PER_PAGE, actions=None, after=None, before="mod000"
    )


@pytest.fixture
def lock_post_log_entry(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(post_log_module.lock_post_log_entry)
    monkeypatch.setattr(mod_log_module, "lock_post_log_entry", mock)
    return mock


@pytest.fixture
def record_mod_action(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(
        mod_actions_module.record_mod_action, return_value=ModActionEntry(id=31)
    )
    monkeypatch.setattr(mod_log_module, "record_mod_action", mock)
    return mock


@pytest.fixture
def record_audit_event(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(audit_events_module.record_audit_event, return_value=None)
    monkeypatch.setattr(mod_log_module, "record_audit_event", mock)
    return mock


def _locked_entry(*, action: str = "post_title_edited", redacted: bool = False) -> PostLogEntry:
    entry = _log_row(
        action=action, details={"old": "Old words", "new": "New words"}, redacted=redacted
    )
    entry.id = 21
    entry.post = _post()
    return entry


async def _redact(service: ModLogService, reason: str = "") -> PostLogEntry:
    return await service.redact(actor=ADMIN, slug="ent111", reason=reason, origin=ORIGIN)


async def test_redact(
    service: ModLogService,
    session: MagicMock,
    lock_post_log_entry: MagicMock,
    record_mod_action: MagicMock,
    record_audit_event: MagicMock,
) -> None:
    entry = _locked_entry()
    lock_post_log_entry.return_value = entry
    order = MagicMock()
    order.attach_mock(record_mod_action, "record_mod_action")
    order.attach_mock(record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    assert await _redact(service) is entry

    lock_post_log_entry.assert_awaited_once_with(session, "ent111")
    assert entry.details == {}
    assert entry.redacted_at is not None
    assert entry.redacted_by_id == ADMIN.id
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.LOG_REDACTED,
            actor_id=ADMIN.id,
            post_id=1,
            post_log_entry_id=21,
            reason=None,
        ),
        call.record_audit_event(
            session,
            action=AuditAction.LOG_REDACTED,
            origin=ORIGIN,
            actor_id=ADMIN.id,
            target_user_id=AUTHOR.id,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_redact_stores_redaction_reason(
    service: ModLogService,
    lock_post_log_entry: MagicMock,
    record_mod_action: MagicMock,
    record_audit_event: MagicMock,
) -> None:
    lock_post_log_entry.return_value = _locked_entry()

    await _redact(service, "  Doxxing  ")

    record_mod_action.assert_awaited_once_with(
        ANY,
        action=ModAction.LOG_REDACTED,
        actor_id=ADMIN.id,
        post_id=1,
        post_log_entry_id=21,
        reason="Doxxing",
    )


async def test_redact_already_redacted(
    service: ModLogService,
    session: MagicMock,
    lock_post_log_entry: MagicMock,
    record_mod_action: MagicMock,
    record_audit_event: MagicMock,
) -> None:
    entry = _locked_entry(redacted=True)
    lock_post_log_entry.return_value = entry

    assert await _redact(service) is entry

    assert entry.redacted_at == AT
    record_mod_action.assert_not_awaited()
    record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("found", [False, True])
async def test_redact_unknown(
    service: ModLogService,
    session: MagicMock,
    lock_post_log_entry: MagicMock,
    record_mod_action: MagicMock,
    found: bool,
) -> None:
    # found: the entry exists but its action isn't redactable
    lock_post_log_entry.return_value = _locked_entry(action="post_removed") if found else None

    with pytest.raises(post_log_module.PostLogEntryNotFound):
        await _redact(service)
    record_mod_action.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_redact_reason_too_long(
    service: ModLogService,
    session: MagicMock,
    lock_post_log_entry: MagicMock,
    record_mod_action: MagicMock,
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _redact(service, "x" * 501)
    lock_post_log_entry.assert_not_awaited()
    record_mod_action.assert_not_awaited()
    session.commit.assert_not_awaited()


def _removed_post() -> Post:
    post = _post()
    post.removed_at = AT
    post.removed_by_id = HOLDER.id
    return post


def _moderation_rows() -> list[PostLogEntry]:
    return [
        _log_row(slug="ent333", action="post_removed"),
        _log_row(slug="ent222", action="post_locked"),
        _log_row(slug="ent111", details={"old": [], "new": ["spoilers"]}),
    ]


@pytest.mark.parametrize(
    "viewer", [None, _user(), AUTHOR_VIEWER], ids=["logged-out", "member", "author"]
)
async def test_post_log_anonymous_actor(
    service: ModLogService, list_post_log: MagicMock, viewer: Viewer | None
) -> None:
    list_post_log.return_value = _moderation_rows()

    entries = await service.post_log(_post(), viewer)

    assert [entry.actor for entry in entries] == [None, None, HOLDER]
    assert [entry.description for entry in entries] == [
        "removed the post",
        "locked the post",
        "added tag 'spoilers'",
    ]


async def test_post_log_names_actor_for_holder(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    list_post_log.return_value = _moderation_rows()

    # each action is named only for its own grant
    entries = await service.post_log(_post(), _user(Grant.POST_REMOVE))

    assert [entry.actor for entry in entries] == [HOLDER, None, HOLDER]


@pytest.mark.parametrize("viewer", [ADMIN, _user(Grant.ALL)], ids=["admin", "all"])
async def test_post_log_names_actor_for_admin(
    service: ModLogService, list_post_log: MagicMock, viewer: Viewer
) -> None:
    list_post_log.return_value = _moderation_rows()

    entries = await service.post_log(_post(), viewer)

    assert [entry.actor for entry in entries] == [HOLDER, HOLDER, HOLDER]


async def test_post_log_no_op_mark_when_anonymous(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    # the moderator removed their own post
    list_post_log.return_value = [_log_row(action="post_removed", actor=AUTHOR)]

    anonymous = await service.post_log(_post(), _user())
    named = await service.post_log(_post(), ADMIN)

    assert (anonymous[0].actor, anonymous[0].is_op) == (None, False)
    assert (named[0].actor, named[0].is_op) == (AUTHOR, True)


async def test_post_log_unknown_action_anonymous(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    # an action outside the named set, and with no grant, is named for admins only
    list_post_log.return_value = [_log_row(action="retired_action")]

    member = await service.post_log(_post(), _user(Grant.ALL))
    admin = await service.post_log(_post(), ADMIN)

    assert member[0].actor is None
    assert admin[0].actor is HOLDER


async def test_post_log_tag_entries_keep_names(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    list_post_log.return_value = [
        _log_row(slug="ent222", action="post_title_edited", details={"old": "A", "new": "B"}),
        _log_row(slug="ent111", details={"old": [], "new": ["a"]}),
    ]

    entries = await service.post_log(_post(), None)

    assert [entry.actor for entry in entries] == [HOLDER, HOLDER]


async def test_post_log_removed_post_hides_tag_and_title_entries(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    list_post_log.return_value = _moderation_rows()

    hidden = await service.post_log(_removed_post(), _user(Grant.COMMENT_REMOVE))
    author = await service.post_log(_removed_post(), AUTHOR_VIEWER)

    assert [entry.slug for entry in hidden] == ["ent333", "ent222"]
    assert [entry.slug for entry in author] == ["ent333", "ent222", "ent111"]


async def test_post_log_reason_none(service: ModLogService, list_post_log: MagicMock) -> None:
    # the reason is on the linked mod_actions row, which the post log doesn't read
    list_post_log.return_value = [_log_row(action="post_removed")]

    entries = await service.post_log(_post(), ADMIN)

    assert entries[0].reason is None
    assert entries[0].comment is None


async def test_mod_log_comment_entry_carries_comment(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    comment = Comment(id=11, slug="k3x9qa")
    list_mod_actions.return_value = (
        [_mod_row(action="comment_removed", reason="off topic", post=_post(), comment=comment)],
        None,
        None,
    )

    page = await service.mod_log(_user(Grant.COMMENT_REMOVE), None, None)

    (entry,) = page.entries
    assert entry.comment is comment
    assert entry.actor is HOLDER
    assert entry.description == "removed a comment"
    assert entry.reason == "off topic"
    list_mod_actions.assert_awaited_once_with(
        service.session,
        limit=MOD_LOG_PER_PAGE,
        actions=frozenset({ModAction.COMMENT_REMOVED, ModAction.COMMENT_UNREMOVED}),
        after=None,
        before=None,
    )


@pytest.mark.parametrize(
    ("action", "details", "description"),
    [
        ("post_distinguished", {"as": "moderator"}, "marked the post as official (Moderator)"),
        ("post_distinguished", {"as": "admin"}, "marked the post as official (Admin)"),
        ("comment_distinguished", {"as": "admin"}, "marked a comment as official (Admin)"),
        ("comment_distinguished", {"as": "retired"}, "marked a comment as official (retired)"),
        ("post_distinguished", {}, "marked the post as official"),
        ("comment_distinguished", {}, "marked a comment as official"),
        ("post_undistinguished", {"as": "admin"}, "removed the official mark from the post"),
        ("comment_undistinguished", {}, "removed the official mark from a comment"),
    ],
)
def test_describe_distinguish(action: str, details: dict[str, object], description: str) -> None:
    assert describe(action, details, redacted=False) == description


def _comment(*, user: User = AUTHOR, values: dict[str, object] | None = None) -> Comment:
    comment = Comment(id=11, slug="k3x9qa", post_id=1, user_id=user.id, text="x")
    for name, value in (values or {}).items():
        setattr(comment, name, value)
    return comment


@pytest.mark.parametrize("viewer", [None, _user()], ids=["logged-out", "member"])
async def test_post_log_distinguish_names_author(
    service: ModLogService, list_post_log: MagicMock, viewer: Viewer | None
) -> None:
    # HOLDER wrote the comment, AUTHOR the post
    comment = _comment(user=HOLDER)
    list_post_log.return_value = [
        _log_row(
            slug="ent222",
            action="comment_distinguished",
            details={"as": "moderator"},
            comment=comment,
        ),
        _log_row(
            slug="ent111", action="post_undistinguished", actor=AUTHOR, details={"as": "admin"}
        ),
    ]

    entries = await service.post_log(_post(), viewer)

    assert [(entry.actor, entry.is_op) for entry in entries] == [(HOLDER, False), (AUTHOR, True)]
    assert [entry.description for entry in entries] == [
        "marked a comment as official (Moderator)",
        "removed the official mark from the post",
    ]
    assert [entry.redact_slug for entry in entries] == [None, None]


@pytest.mark.parametrize("action", ["post_undistinguished", "comment_undistinguished"])
async def test_post_log_undistinguish_by_admin_unnamed(
    service: ModLogService, list_post_log: MagicMock, action: str
) -> None:
    comment = _comment() if action.startswith("comment") else None
    list_post_log.return_value = [
        _log_row(action=action, actor=ADMIN_USER, details={"as": "moderator"}, comment=comment)
    ]

    logged_out = await service.post_log(_post(), None)
    author = await service.post_log(_post(), AUTHOR_VIEWER)
    holder = await service.post_log(_post(), _user(Grant.DISTINGUISH))
    admin = await service.post_log(_post(), ADMIN)

    assert [logged_out[0].actor, author[0].actor] == [None, None]
    assert [holder[0].actor, admin[0].actor] == [ADMIN_USER, ADMIN_USER]


async def test_post_log_distinguish_on_removed_post(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    list_post_log.return_value = [
        _log_row(slug="ent333", action="post_distinguished", actor=AUTHOR),
        _log_row(slug="ent222", action="comment_distinguished", comment=_comment(user=HOLDER)),
        _log_row(slug="ent111", action="post_undistinguished", actor=AUTHOR),
    ]

    hidden = await service.post_log(_removed_post(), _user(Grant.COMMENT_REMOVE))
    author = await service.post_log(_removed_post(), AUTHOR_VIEWER)

    assert [entry.slug for entry in hidden] == ["ent222"]
    assert [entry.slug for entry in author] == ["ent333", "ent222", "ent111"]


async def test_post_log_no_op_marker_on_hidden_post(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    # the post's author distinguished their own comment: "(OP)" would name the post's author
    list_post_log.return_value = [
        _log_row(slug="ent222", action="comment_distinguished", actor=AUTHOR, comment=_comment())
    ]

    for viewer in (None, _user(Grant.COMMENT_REMOVE)):
        (entry,) = await service.post_log(_removed_post(), viewer)
        assert entry.actor is AUTHOR
        assert not entry.is_op
    (entry,) = await service.post_log(_removed_post(), AUTHOR_VIEWER)
    assert entry.is_op


@pytest.mark.parametrize(
    ("values", "absent_for", "present_for"),
    [
        (
            {"removed_at": AT, "removed_by_id": 8},
            [None, _user()],
            [AUTHOR_VIEWER, _user(Grant.COMMENT_REMOVE)],
        ),
        ({"deleted_at": AT}, [None, AUTHOR_VIEWER, _user(Grant.ALL)], [ADMIN]),
        ({"deleted_at": AT, "text": None}, [ADMIN], []),
    ],
    ids=["removed", "deleted", "purged"],
)
async def test_post_log_distinguish_hidden_comment(
    service: ModLogService,
    list_post_log: MagicMock,
    values: dict[str, object],
    absent_for: list[Viewer | None],
    present_for: list[Viewer],
) -> None:
    list_post_log.return_value = [
        _log_row(slug="ent222", action="comment_distinguished", comment=_comment(values=values)),
        _log_row(slug="ent111", action="post_locked"),
    ]

    for viewer in absent_for:
        entries = await service.post_log(_post(), viewer)
        assert [entry.slug for entry in entries] == ["ent111"]
    for viewer in present_for:
        entries = await service.post_log(_post(), viewer)
        assert [entry.slug for entry in entries] == ["ent222", "ent111"]


async def test_post_log_comment_entry_carries_comment(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    comment = _comment()
    list_post_log.return_value = [
        _log_row(action="comment_distinguished", details={"as": "admin"}, comment=comment)
    ]

    (entry,) = await service.post_log(_post(), None)

    assert entry.comment is comment
    assert entry.post is None


async def test_mod_log_describes_distinguish_from_entry(
    service: ModLogService, list_mod_actions: MagicMock
) -> None:
    comment = _comment()
    entry = _log_row(action="comment_distinguished", details={"as": "admin"}, comment=comment)
    list_mod_actions.return_value = (
        [_mod_row(action="comment_distinguished", post=_post(), entry=entry, comment=comment)],
        None,
        None,
    )

    page = await service.mod_log(_user(Grant.DISTINGUISH), None, None)

    (line,) = page.entries
    assert line.description == "marked a comment as official (Admin)"
    assert line.comment is comment
    assert line.redact_slug is None
    list_mod_actions.assert_awaited_once_with(
        service.session,
        limit=MOD_LOG_PER_PAGE,
        actions=frozenset(
            {
                ModAction.POST_DISTINGUISHED,
                ModAction.POST_UNDISTINGUISHED,
                ModAction.COMMENT_DISTINGUISHED,
                ModAction.COMMENT_UNDISTINGUISHED,
            }
        ),
        after=None,
        before=None,
    )


# moving

MOVE_DETAILS: dict[str, object] = {"old": "anime", "new": "manga"}


@pytest.mark.parametrize(
    ("details", "description"),
    [(MOVE_DETAILS, "moved the post from ~anime to ~manga"), ({}, "moved the post")],
    ids=["paths", "purged"],
)
def test_describe_move(details: dict[str, object], description: str) -> None:
    assert describe("post_moved", details, redacted=False) == description


@pytest.mark.parametrize(
    ("viewer", "actor"),
    [
        (None, None),
        (AUTHOR_VIEWER, None),
        (_user(*(grant for grant in Grant if grant not in (Grant.ALL, Grant.POST_MOVE))), None),
        (_user(Grant.POST_MOVE), HOLDER),
        (ADMIN, HOLDER),
    ],
    ids=["logged-out", "author", "other-grants", "move-holder", "admin"],
)
async def test_post_log_move_by_moderator(
    service: ModLogService, list_post_log: MagicMock, viewer: Viewer | None, actor: User | None
) -> None:
    list_post_log.return_value = [_log_row(action="post_moved", details=MOVE_DETAILS)]

    (entry,) = await service.post_log(_post(), viewer)

    assert entry.actor is actor
    assert not entry.is_op
    assert entry.description == "moved the post from ~anime to ~manga"
    assert entry.redact_slug is None


@pytest.mark.parametrize("viewer", [None, _user()], ids=["logged-out", "member"])
async def test_post_log_move_by_author_named(
    service: ModLogService, list_post_log: MagicMock, viewer: Viewer | None
) -> None:
    list_post_log.return_value = [_log_row(action="post_moved", actor=AUTHOR, details=MOVE_DETAILS)]

    (entry,) = await service.post_log(_post(), viewer)

    assert entry.actor is AUTHOR
    assert entry.is_op


async def test_post_log_move_on_removed_post(
    service: ModLogService, list_post_log: MagicMock
) -> None:
    list_post_log.return_value = [
        _log_row(slug="ent222", action="post_moved", details=MOVE_DETAILS),
        _log_row(slug="ent111", action="post_removed"),
    ]

    hidden = await service.post_log(_removed_post(), _user(Grant.POST_MOVE))
    author = await service.post_log(_removed_post(), AUTHOR_VIEWER)

    assert [entry.slug for entry in hidden] == ["ent111"]
    assert [entry.slug for entry in author] == ["ent222", "ent111"]


async def test_mod_log_move(service: ModLogService, list_mod_actions: MagicMock) -> None:
    entry = _log_row(action="post_moved", details=MOVE_DETAILS)
    list_mod_actions.return_value = (
        [_mod_row(action="post_moved", reason="wrong group", post=_post(), entry=entry)],
        None,
        None,
    )

    page = await service.mod_log(_user(Grant.POST_MOVE), None, None)

    (line,) = page.entries
    assert line.description == "moved the post from ~anime to ~manga"
    assert line.reason == "wrong group"
    assert line.redact_slug is None
