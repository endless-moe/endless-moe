from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.mod_actions import ModActionNotFound
from endless_moe.data.post_log import PostLogEntryNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, ModActionEntry, Post, PostLogEntry, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import mod_log as mod_log_module
from endless_moe.services.mod_log import (
    MOD_LOG_PER_PAGE,
    LogEntry,
    ModLogPage,
    ModLogService,
    describe,
)
from tests.unit.builders import CommentFields, make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

AT = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
ORIGIN = Origin("203.0.113.5", "UA")
ADMIN = make_viewer(id=1, username="Admin", is_admin=True)
# wrote the builders' default post and comment
AUTHOR = make_viewer(id=3, username="SomeOne")
MOVE_DETAILS: dict[str, object] = {"old": "anime", "new": "manga"}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        mod_log_module,
        "list_post_log",
        "list_mod_actions",
        "team_conversation_slugs_for_bans",
        "lock_post_log_entry",
        "record_mod_action",
        "record_audit_event",
    )
    calls.list_post_log.return_value = []
    calls.list_mod_actions.return_value = ([], None, None)
    calls.team_conversation_slugs_for_bans.return_value = {}
    calls.record_mod_action.return_value = ModActionEntry(id=31)
    calls.record_audit_event.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModLogService:
    return ModLogService(session)


def _log_row(
    *,
    slug: str = "ent111",
    action: str = "post_tags_edited",
    actor: User | None = None,
    details: dict[str, object] | None = None,
    redacted: bool = False,
    comment: Comment | None = None,
) -> PostLogEntry:
    """Return a post log row for post 1, by Helper unless `actor` is given."""
    actor = actor or make_user(id=8, username="Helper")
    return PostLogEntry(
        slug=slug,
        created_at=AT,
        action=action,
        actor_id=actor.id,
        actor=actor,
        post_id=1,
        comment_id=None if comment is None else comment.id,
        comment=comment,
        details=details or {},
        redacted_at=AT if redacted else None,
    )


def _mod_row(
    *,
    slug: str = "mod111",
    action: str = "post_tags_edited",
    actor: User | None = None,
    reason: str | None = None,
    details: dict[str, object] | None = None,
    post: Post | None = None,
    target_user: User | None = None,
    entry: PostLogEntry | None = None,
    comment: Comment | None = None,
) -> ModActionEntry:
    """Return a moderation log row, by Helper unless `actor` is given."""
    return ModActionEntry(
        slug=slug,
        created_at=AT,
        action=action,
        actor=actor or make_user(id=8, username="Helper"),
        reason=reason,
        details=details or {},
        post=post,
        target_user=target_user,
        post_log_entry=entry,
        comment=comment,
    )


def _actors(entries: list[LogEntry]) -> list[str | None]:
    """Return the actors' usernames, `None` for an entry without an actor."""
    return [entry.actor.username if entry.actor else None for entry in entries]


# describing


@pytest.mark.parametrize(
    ("action", "details", "description"),
    [
        pytest.param(
            "post_tags_edited",
            {"old": ["news"], "new": ["news", "spoilers"]},
            "added tag 'spoilers'",
            id="tag-added",
        ),
        pytest.param(
            "post_tags_edited",
            {"old": [], "new": ["a", "b"]},
            "added tags 'a', 'b'",
            id="tags-added",
        ),
        pytest.param(
            "post_tags_edited",
            {"old": ["a", "news"], "new": ["a"]},
            "removed tag 'news'",
            id="tag-removed",
        ),
        pytest.param(
            "post_tags_edited",
            {"old": ["a", "b", "c"], "new": ["c", "d"]},
            "added tag 'd' and removed tags 'a', 'b'",
            id="tag-added-and-two-removed",
        ),
        pytest.param("post_tags_edited", {}, "changed the tags", id="tags-purged"),
        pytest.param(
            "post_title_edited",
            {"old": "Old words", "new": "New words"},
            'changed the title from "Old words" to "New words"',
            id="title",
        ),
        pytest.param("post_title_edited", {}, "changed the title", id="title-purged"),
        pytest.param(
            "grant_added",
            {"grant": "post.edit_tags"},
            'gave the grant "Edit tags"',
            id="grant-added",
        ),
        pytest.param(
            "grant_removed",
            {"grant": "all"},
            'took away the grant "Everything"',
            id="grant-removed",
        ),
        pytest.param(
            "grant_added",
            {"grant": "post.retired"},
            'gave the grant "post.retired"',
            id="unknown-grant-value",
        ),
        pytest.param(
            "mod_note_added",
            {"type": "spam_warning", "note_id": 5},
            "added a mod note (Spam warning)",
            id="mod-note-added",
        ),
        pytest.param(
            "mod_note_deleted",
            {"type": "general"},
            "deleted a mod note (General)",
            id="mod-note-deleted",
        ),
        pytest.param(
            "mod_note_deleted",
            {"type": "retired_type"},
            "deleted a mod note (retired_type)",
            id="unknown-note-type",
        ),
        pytest.param(
            "user_banned",
            {"days": 7, "replaced": False, "ban_id": 5},
            "banned the user for 7 days",
            id="ban-days",
        ),
        pytest.param(
            "user_banned",
            {"days": 1, "replaced": False, "ban_id": 5},
            "banned the user for 1 day",
            id="ban-one-day",
        ),
        pytest.param(
            "user_banned",
            {"days": None, "replaced": False, "ban_id": 5},
            "banned the user permanently",
            id="ban-permanent",
        ),
        pytest.param(
            "user_banned",
            {"days": 30, "replaced": True, "ban_id": 5},
            "banned the user for 30 days (replacing an earlier ban)",
            id="ban-days-replacing",
        ),
        pytest.param(
            "user_banned",
            {"days": None, "replaced": True, "ban_id": 5},
            "banned the user permanently (replacing an earlier ban)",
            id="ban-permanent-replacing",
        ),
        pytest.param("user_unbanned", {}, "unbanned the user", id="unbanned"),
        pytest.param(
            "reports_approved", {"count": 3}, "approved; 3 reports closed", id="reports-approved"
        ),
        pytest.param(
            "reports_approved", {"count": 1}, "approved; 1 report closed", id="one-report-approved"
        ),
        pytest.param(
            "report_reason_added",
            {"label": "Spam"},
            'added the report reason "Spam"',
            id="report-reason-added",
        ),
        pytest.param(
            "report_reason_edited",
            {"label": "Spam"},
            'edited the report reason "Spam"',
            id="report-reason-edited",
        ),
        pytest.param(
            "report_reason_edited",
            {"label": "Spam", "moved": "up"},
            'moved the report reason "Spam" up',
            id="report-reason-moved-up",
        ),
        pytest.param(
            "report_reason_edited",
            {"label": "Spam", "moved": "down"},
            'moved the report reason "Spam" down',
            id="report-reason-moved-down",
        ),
        pytest.param(
            "report_reason_retired",
            {"label": "Spam"},
            'retired the report reason "Spam"',
            id="report-reason-retired",
        ),
        pytest.param(
            "report_reason_restored",
            {"label": "Spam"},
            'restored the report reason "Spam"',
            id="report-reason-restored",
        ),
        pytest.param("log_redacted", {}, "removed the details of a log entry", id="log-redacted"),
        pytest.param("post_removed", {}, "removed the post", id="post-removed"),
        pytest.param("post_unremoved", {}, "restored the post", id="post-unremoved"),
        pytest.param("post_locked", {}, "locked the post", id="post-locked"),
        pytest.param("post_unlocked", {}, "unlocked the post", id="post-unlocked"),
        pytest.param("post_deleted", {}, "deleted the post", id="post-deleted"),
        pytest.param("comment_removed", {}, "removed a comment", id="comment-removed"),
        pytest.param("comment_unremoved", {}, "restored a comment", id="comment-unremoved"),
        pytest.param("comment_locked", {}, "locked a comment", id="comment-locked"),
        pytest.param("comment_unlocked", {}, "unlocked a comment", id="comment-unlocked"),
        pytest.param("comment_deleted", {}, "deleted a comment", id="comment-deleted"),
        pytest.param(
            "post_distinguished",
            {"as": "moderator"},
            "marked the post as official (Moderator)",
            id="post-distinguished-moderator",
        ),
        pytest.param(
            "post_distinguished",
            {"as": "admin"},
            "marked the post as official (Admin)",
            id="post-distinguished-admin",
        ),
        pytest.param(
            "post_distinguished", {}, "marked the post as official", id="post-distinguished-purged"
        ),
        pytest.param(
            "post_undistinguished",
            {"as": "admin"},
            "removed the official mark from the post",
            id="post-undistinguished",
        ),
        pytest.param(
            "comment_distinguished",
            {"as": "admin"},
            "marked a comment as official (Admin)",
            id="comment-distinguished",
        ),
        pytest.param(
            "comment_distinguished",
            {"as": "retired"},
            "marked a comment as official (retired)",
            id="comment-distinguished-unknown-value",
        ),
        pytest.param(
            "comment_distinguished",
            {},
            "marked a comment as official",
            id="comment-distinguished-no-details",
        ),
        pytest.param(
            "comment_undistinguished",
            {},
            "removed the official mark from a comment",
            id="comment-undistinguished",
        ),
        pytest.param(
            "post_moved",
            {"old": "anime", "new": "manga"},
            "moved the post from ~anime to ~manga",
            id="move",
        ),
        pytest.param("post_moved", {}, "moved the post", id="move-purged"),
        pytest.param(
            "tag_added",
            {"path": "ask.survey"},
            'added the tag "ask.survey"',
            id="listed-tag-added",
        ),
        pytest.param(
            "tag_edited",
            {"path": "ask.survey"},
            'edited the tag "ask.survey"',
            id="listed-tag-edited",
        ),
        pytest.param(
            "tag_retired",
            {"path": "ask.survey"},
            'retired the tag "ask.survey"',
            id="listed-tag-retired",
        ),
        pytest.param(
            "tag_restored",
            {"path": "ask.survey"},
            'restored the tag "ask.survey"',
            id="listed-tag-restored",
        ),
        pytest.param("post_retired", {}, "post_retired", id="unknown-action"),
    ],
)
def test_describe(action: str, details: dict[str, object], description: str) -> None:
    assert describe(action, details, redacted=False) == description


@pytest.mark.parametrize(
    ("action", "description"),
    [
        ("post_tags_edited", "changed the tags (details removed by an admin)"),
        ("post_title_edited", "changed the title (details removed by an admin)"),
    ],
)
def test_describe_redacted(action: str, description: str) -> None:
    assert describe(action, {}, redacted=True) == description


# the post log


async def test_post_log(service: ModLogService, session: MagicMock, calls: SimpleNamespace) -> None:
    author = make_user(id=3, username="SomeOne")
    helper = make_user(id=8, username="Helper")
    calls.list_post_log.return_value = [
        _log_row(
            slug="ent333",
            action="post_title_edited",
            actor=author,
            details={"old": "A", "new": "B"},
        ),
        _log_row(slug="ent222", action="post_title_edited", actor=helper, redacted=True),
        _log_row(
            slug="ent111",
            action="post_tags_edited",
            actor=helper,
            details={"old": [], "new": ["spoilers"]},
        ),
    ]

    entries = await service.post_log(make_post(id=1, user=author), None)

    calls.list_post_log.assert_awaited_once_with(session, 1)
    assert entries == [
        LogEntry(
            slug="ent333",
            created_at=AT,
            action="post_title_edited",
            actor=author,
            is_op=True,
            description='changed the title from "A" to "B"',
            reason=None,
            redact_slug="ent333",
            post=None,
            target_user=None,
        ),
        LogEntry(
            slug="ent222",
            created_at=AT,
            action="post_title_edited",
            actor=helper,
            is_op=False,
            description="changed the title (details removed by an admin)",
            reason=None,
            redact_slug=None,
            post=None,
            target_user=None,
        ),
        LogEntry(
            slug="ent111",
            created_at=AT,
            action="post_tags_edited",
            actor=helper,
            is_op=False,
            description="added tag 'spoilers'",
            reason=None,
            redact_slug="ent111",
            post=None,
            target_user=None,
        ),
    ]


async def test_post_log_deleted_actor(
    service: ModLogService, calls: SimpleNamespace, post: Post
) -> None:
    gone = make_user(id=5, username=None, deleted_at=AT)
    calls.list_post_log.return_value = [_log_row(actor=gone)]

    entries = await service.post_log(post, None)

    assert entries[0].actor is gone


@pytest.mark.parametrize(
    "viewer", [None, AUTHOR, make_viewer(Grant.ALL)], ids=["logged-out", "author", "all"]
)
async def test_post_log_hidden_for_deleted_post(
    service: ModLogService, calls: SimpleNamespace, viewer: Viewer | None
) -> None:
    assert await service.post_log(make_post(deleted_at=AT), viewer) == []
    calls.list_post_log.assert_not_awaited()


async def test_post_log_admin_sees_deleted(service: ModLogService, calls: SimpleNamespace) -> None:
    calls.list_post_log.return_value = [_log_row(slug="ent111")]

    entries = await service.post_log(make_post(deleted_at=AT), ADMIN)

    assert [entry.slug for entry in entries] == ["ent111"]


async def test_post_log_purged_post(service: ModLogService, calls: SimpleNamespace) -> None:
    assert await service.post_log(make_post(title=None, deleted_at=AT), ADMIN) == []
    calls.list_post_log.assert_not_awaited()


@pytest.mark.parametrize(
    ("viewer", "actors"),
    [
        (None, [None, None, "Helper"]),
        (make_viewer(), [None, None, "Helper"]),
        (AUTHOR, [None, None, "Helper"]),
        # each grant only shows who did its own action
        (make_viewer(Grant.POST_REMOVE), ["Helper", None, "Helper"]),
        (make_viewer(Grant.ALL), ["Helper", "Helper", "Helper"]),
        (ADMIN, ["Helper", "Helper", "Helper"]),
    ],
    ids=["logged-out", "member", "author", "remove-holder", "all", "admin"],
)
async def test_post_log_actor(
    service: ModLogService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer | None,
    actors: list[str | None],
) -> None:
    calls.list_post_log.return_value = [
        _log_row(action="post_removed"),
        _log_row(action="post_locked"),
        _log_row(action="post_tags_edited", details={"old": [], "new": ["spoilers"]}),
    ]

    entries = await service.post_log(post, viewer)

    assert _actors(entries) == actors
    assert [entry.description for entry in entries] == [
        "removed the post",
        "locked the post",
        "added tag 'spoilers'",
    ]
    # the reason is on the linked mod_actions row, which the post log doesn't read
    assert [entry.reason for entry in entries] == [None, None, None]
    assert [entry.comment for entry in entries] == [None, None, None]


@pytest.mark.parametrize(
    ("viewer", "actor", "is_op"),
    [(make_viewer(), None, False), (ADMIN, "SomeOne", True)],
    ids=["member", "admin"],
)
async def test_post_log_op_mark_needs_actor(
    service: ModLogService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer,
    actor: str | None,
    is_op: bool,
) -> None:
    # the moderator removed their own post
    calls.list_post_log.return_value = [_log_row(action="post_removed", actor=post.user)]

    entries = await service.post_log(post, viewer)

    assert _actors(entries) == [actor]
    assert entries[0].is_op is is_op


@pytest.mark.parametrize(
    ("viewer", "actor"),
    [(make_viewer(Grant.ALL), None), (ADMIN, "Helper")],
    ids=["all", "admin"],
)
async def test_post_log_unknown_action(
    service: ModLogService, calls: SimpleNamespace, post: Post, viewer: Viewer, actor: str | None
) -> None:
    # only admins see who did an action the code doesn't know
    calls.list_post_log.return_value = [_log_row(action="retired_action")]

    assert _actors(await service.post_log(post, viewer)) == [actor]


@pytest.mark.parametrize("viewer", [None, make_viewer()], ids=["logged-out", "member"])
async def test_post_log_distinguish_names_author(
    service: ModLogService, calls: SimpleNamespace, post: Post, viewer: Viewer | None
) -> None:
    # Helper wrote the comment, SomeOne the post
    helper = make_user(id=8, username="Helper")
    comment = make_comment(post=post, user=helper)
    calls.list_post_log.return_value = [
        _log_row(
            action="comment_distinguished",
            actor=helper,
            details={"as": "moderator"},
            comment=comment,
        ),
        _log_row(action="post_undistinguished", actor=post.user, details={"as": "admin"}),
    ]

    entries = await service.post_log(post, viewer)

    assert _actors(entries) == ["Helper", "SomeOne"]
    assert [entry.is_op for entry in entries] == [False, True]
    assert [entry.description for entry in entries] == [
        "marked a comment as official (Moderator)",
        "removed the official mark from the post",
    ]
    assert [entry.redact_slug for entry in entries] == [None, None]
    assert [entry.comment for entry in entries] == [comment, None]
    assert [entry.post for entry in entries] == [None, None]


@pytest.mark.parametrize(
    ("viewer", "actor"),
    [
        (None, None),
        (AUTHOR, None),
        (make_viewer(Grant.DISTINGUISH), "Admin"),
        (ADMIN, "Admin"),
    ],
    ids=["logged-out", "author", "distinguish-holder", "admin"],
)
async def test_post_log_undistinguish_by_admin(
    service: ModLogService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer | None,
    actor: str | None,
) -> None:
    admin = make_user(id=1, username="Admin", is_admin=True)
    calls.list_post_log.return_value = [
        _log_row(action="post_undistinguished", actor=admin, details={"as": "moderator"}),
        _log_row(
            action="comment_undistinguished",
            actor=admin,
            details={"as": "moderator"},
            comment=make_comment(post=post),
        ),
    ]

    assert _actors(await service.post_log(post, viewer)) == [actor, actor]


@pytest.mark.parametrize(
    ("viewer", "actor"),
    [
        (None, None),
        (AUTHOR, None),
        (
            make_viewer(*(grant for grant in Grant if grant not in (Grant.ALL, Grant.POST_MOVE))),
            None,
        ),
        (make_viewer(Grant.POST_MOVE), "Helper"),
        (ADMIN, "Helper"),
    ],
    ids=["logged-out", "author", "other-grants", "move-holder", "admin"],
)
async def test_post_log_move_by_moderator(
    service: ModLogService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer | None,
    actor: str | None,
) -> None:
    calls.list_post_log.return_value = [_log_row(action="post_moved", details=MOVE_DETAILS)]

    entries = await service.post_log(post, viewer)

    assert _actors(entries) == [actor]
    assert not entries[0].is_op
    assert entries[0].description == "moved the post from ~anime to ~manga"
    assert entries[0].redact_slug is None


@pytest.mark.parametrize("viewer", [None, make_viewer()], ids=["logged-out", "member"])
async def test_post_log_move_by_author(
    service: ModLogService, calls: SimpleNamespace, post: Post, viewer: Viewer | None
) -> None:
    calls.list_post_log.return_value = [
        _log_row(action="post_moved", actor=post.user, details=MOVE_DETAILS)
    ]

    (entry,) = await service.post_log(post, viewer)

    assert entry.actor is post.user
    assert entry.is_op


@pytest.mark.parametrize(
    ("viewer", "actions"),
    [
        (None, ["post_removed", "post_locked", "comment_distinguished"]),
        (
            make_viewer(Grant.COMMENT_REMOVE),
            ["post_removed", "post_locked", "comment_distinguished"],
        ),
        (make_viewer(Grant.POST_MOVE), ["post_removed", "post_locked", "comment_distinguished"]),
        (
            AUTHOR,
            [
                "post_removed",
                "post_locked",
                "comment_distinguished",
                "post_tags_edited",
                "post_title_edited",
                "post_distinguished",
                "post_undistinguished",
                "post_moved",
            ],
        ),
    ],
    ids=["logged-out", "comment-holder", "move-holder", "author"],
)
async def test_post_log_removed_post(
    service: ModLogService, calls: SimpleNamespace, viewer: Viewer | None, actions: list[str]
) -> None:
    post = make_post(removed_at=AT)
    helper = make_user(id=8, username="Helper")
    calls.list_post_log.return_value = [
        _log_row(action="post_removed"),
        _log_row(action="post_locked"),
        _log_row(
            action="comment_distinguished",
            actor=helper,
            comment=make_comment(post=post, user=helper),
        ),
        _log_row(action="post_tags_edited", details={"old": [], "new": ["spoilers"]}),
        _log_row(action="post_title_edited", details={"old": "A", "new": "B"}),
        _log_row(action="post_distinguished", actor=post.user),
        _log_row(action="post_undistinguished", actor=post.user),
        _log_row(action="post_moved", details=MOVE_DETAILS),
    ]

    entries = await service.post_log(post, viewer)

    assert [entry.action for entry in entries] == actions


@pytest.mark.parametrize(
    ("viewer", "is_op"),
    [(None, False), (make_viewer(Grant.COMMENT_REMOVE), False), (AUTHOR, True)],
    ids=["logged-out", "comment-holder", "author"],
)
async def test_post_log_op_mark_on_removed_post(
    service: ModLogService, calls: SimpleNamespace, viewer: Viewer | None, is_op: bool
) -> None:
    # the post's author distinguished their own comment, so "(OP)" would reveal who wrote the
    # removed post
    post = make_post(removed_at=AT)
    calls.list_post_log.return_value = [
        _log_row(
            action="comment_distinguished",
            actor=post.user,
            comment=make_comment(post=post, user=post.user),
        )
    ]

    (entry,) = await service.post_log(post, viewer)

    assert entry.actor is post.user
    assert entry.is_op is is_op


@pytest.mark.parametrize(
    ("values", "viewer", "slugs"),
    [
        pytest.param({"removed_at": AT}, None, ["ent111"], id="removed-logged-out"),
        pytest.param({"removed_at": AT}, make_viewer(), ["ent111"], id="removed-member"),
        pytest.param({"removed_at": AT}, AUTHOR, ["ent222", "ent111"], id="removed-author"),
        pytest.param(
            {"removed_at": AT},
            make_viewer(Grant.COMMENT_REMOVE),
            ["ent222", "ent111"],
            id="removed-holder",
        ),
        pytest.param({"deleted_at": AT}, None, ["ent111"], id="deleted-logged-out"),
        pytest.param({"deleted_at": AT}, AUTHOR, ["ent111"], id="deleted-author"),
        pytest.param({"deleted_at": AT}, make_viewer(Grant.ALL), ["ent111"], id="deleted-all"),
        pytest.param({"deleted_at": AT}, ADMIN, ["ent222", "ent111"], id="deleted-admin"),
        pytest.param({"deleted_at": AT, "text": None}, ADMIN, ["ent111"], id="purged-admin"),
    ],
)
async def test_post_log_distinguish_hidden_comment(
    service: ModLogService,
    calls: SimpleNamespace,
    post: Post,
    values: CommentFields,
    viewer: Viewer | None,
    slugs: list[str],
) -> None:
    calls.list_post_log.return_value = [
        _log_row(slug="ent222", action="comment_distinguished", comment=make_comment(**values)),
        _log_row(slug="ent111", action="post_locked"),
    ]

    entries = await service.post_log(post, viewer)

    assert [entry.slug for entry in entries] == slugs


# the moderation log


@pytest.mark.parametrize("viewer", [ADMIN, make_viewer(Grant.ALL)], ids=["admin", "all"])
async def test_mod_log_every_action(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace, viewer: Viewer
) -> None:
    page = await service.mod_log(viewer, None, None)

    assert page == ModLogPage([], None, None)
    calls.list_mod_actions.assert_awaited_once_with(
        session, limit=MOD_LOG_PER_PAGE, actions=None, after=None, before=None
    )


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
    calls: SimpleNamespace,
    grants: tuple[Grant, ...],
    actions: set[ModAction],
) -> None:
    await service.mod_log(make_viewer(*grants), None, None)

    assert calls.list_mod_actions.await_args.kwargs["actions"] == frozenset(actions)


async def test_mod_log_admin_deletions_need_all(
    service: ModLogService, calls: SimpleNamespace
) -> None:
    viewer = make_viewer(*(grant for grant in Grant if grant != Grant.ALL))

    await service.mod_log(viewer, None, None)

    actions = calls.list_mod_actions.await_args.kwargs["actions"]
    assert ModAction.POST_REMOVED in actions
    assert ModAction.POST_DELETED not in actions
    assert ModAction.COMMENT_DELETED not in actions


@pytest.mark.parametrize(
    "viewer",
    [
        make_viewer(),
        make_viewer(Grant.ALL, Grant.EDIT_TAGS, banned=True),
        make_viewer(Grant.ALL, Grant.EDIT_TAGS, is_admin=True, banned=True),
    ],
    ids=["no-grants", "banned-holder", "banned-admin"],
)
async def test_mod_log_refused(
    service: ModLogService, calls: SimpleNamespace, viewer: Viewer
) -> None:
    with pytest.raises(NotAllowed):
        await service.mod_log(viewer, None, None)
    calls.list_mod_actions.assert_not_awaited()


async def test_mod_log_reads_entry_values(
    service: ModLogService, calls: SimpleNamespace, post: Post
) -> None:
    helper = make_user(id=8, username="Helper")
    entry = _log_row(slug="ent111", details={"old": ["news"], "new": []})
    redacted = _log_row(slug="ent222", action="post_title_edited", redacted=True)
    calls.list_mod_actions.return_value = (
        [
            _mod_row(
                slug="mod111",
                action="post_tags_edited",
                actor=helper,
                reason="Spoilers",
                post=post,
                entry=entry,
                target_user=post.user,
            ),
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
        actor=helper,
        is_op=False,
        description="removed tag 'news'",
        reason="Spoilers",
        redact_slug="ent111",
        post=post,
        target_user=post.user,
    )
    # redaction keeps the moderator's reason
    assert second.description == "changed the title (details removed by an admin)"
    assert second.reason == "Typo"
    assert second.redact_slug is None


@pytest.mark.parametrize("viewer", [ADMIN, make_viewer(Grant.ALL)], ids=["admin", "all"])
async def test_mod_log_grant_row(
    service: ModLogService, calls: SimpleNamespace, viewer: Viewer
) -> None:
    target = make_user()
    calls.list_mod_actions.return_value = (
        [_mod_row(action="grant_added", details={"grant": "all"}, target_user=target)],
        None,
        None,
    )

    page = await service.mod_log(viewer, None, None)

    (entry,) = page.entries
    assert entry.description == 'gave the grant "Everything"'
    assert entry.target_user is target
    assert entry.redact_slug is None
    assert entry.conversation_slug is None
    calls.team_conversation_slugs_for_bans.assert_not_awaited()


def _ban_rows() -> list[ModActionEntry]:
    return [
        _mod_row(action="user_unbanned"),
        _mod_row(action="user_banned", details={"days": 7, "replaced": True, "ban_id": 52}),
        _mod_row(action="user_banned", details={"days": None, "replaced": False, "ban_id": 51}),
    ]


async def test_mod_log_ban_conversation_slug(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.list_mod_actions.return_value = (_ban_rows(), None, None)
    # ban 51 has no conversation
    calls.team_conversation_slugs_for_bans.return_value = {52: "convaaaa"}

    page = await service.mod_log(make_viewer(Grant.USER_BAN, Grant.MODMAIL), None, None)

    calls.team_conversation_slugs_for_bans.assert_awaited_once_with(session, {51, 52})
    assert [entry.conversation_slug for entry in page.entries] == [None, "convaaaa", None]


async def test_mod_log_ban_link_needs_modmail(
    service: ModLogService, calls: SimpleNamespace
) -> None:
    calls.list_mod_actions.return_value = (_ban_rows(), None, None)
    calls.team_conversation_slugs_for_bans.return_value = {52: "convaaaa"}

    page = await service.mod_log(make_viewer(Grant.USER_BAN), None, None)

    calls.team_conversation_slugs_for_bans.assert_not_awaited()
    assert [entry.conversation_slug for entry in page.entries] == [None, None, None]


async def test_mod_log_redaction_row(
    service: ModLogService, calls: SimpleNamespace, post: Post
) -> None:
    blanked = _log_row(redacted=True)
    calls.list_mod_actions.return_value = (
        [_mod_row(action="log_redacted", reason="Doxxing", post=post, entry=blanked)],
        None,
        None,
    )

    page = await service.mod_log(ADMIN, None, None)

    assert page.entries[0].description == "removed the details of a log entry"
    assert page.entries[0].reason == "Doxxing"
    assert page.entries[0].redact_slug is None


async def test_mod_log_deleted_post_hidden(service: ModLogService, calls: SimpleNamespace) -> None:
    post = make_post(deleted_at=AT)
    calls.list_mod_actions.return_value = ([_mod_row(post=post, entry=_log_row())], None, None)

    page = await service.mod_log(make_viewer(Grant.ALL), None, None)

    assert page.entries[0].post is None


async def test_mod_log_deleted_post_for_admin(
    service: ModLogService, calls: SimpleNamespace
) -> None:
    post = make_post(deleted_at=AT)
    calls.list_mod_actions.return_value = ([_mod_row(post=post, entry=_log_row())], None, None)

    page = await service.mod_log(ADMIN, None, None)

    assert page.entries[0].post is post


async def test_mod_log_hides_purged_post(service: ModLogService, calls: SimpleNamespace) -> None:
    post = make_post(title=None, deleted_at=AT)
    calls.list_mod_actions.return_value = (
        [_mod_row(action="post_tags_edited", post=post, entry=_log_row(details={}))],
        None,
        None,
    )

    page = await service.mod_log(ADMIN, None, None)

    assert page.entries[0].post is None
    assert page.entries[0].description == "changed the tags"


async def test_mod_log_unknown_cursor(service: ModLogService, calls: SimpleNamespace) -> None:
    calls.list_mod_actions.side_effect = ModActionNotFound("nope00")

    with pytest.raises(ModActionNotFound):
        await service.mod_log(ADMIN, "nope00", None)
    assert calls.list_mod_actions.await_args.kwargs["after"] == "nope00"


async def test_mod_log_before(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.list_mod_actions.return_value = ([_mod_row(slug="mod111")], "mod111", "mod111")

    page = await service.mod_log(ADMIN, None, "mod000")

    assert (page.next_after, page.prev_before) == ("mod111", "mod111")
    calls.list_mod_actions.assert_awaited_once_with(
        session, limit=MOD_LOG_PER_PAGE, actions=None, after=None, before="mod000"
    )


async def test_mod_log_comment_entry_carries_comment(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    helper = make_user(id=8, username="Helper")
    calls.list_mod_actions.return_value = (
        [
            _mod_row(
                action="comment_removed",
                actor=helper,
                reason="off topic",
                post=comment.post,
                comment=comment,
            )
        ],
        None,
        None,
    )

    page = await service.mod_log(make_viewer(Grant.COMMENT_REMOVE), None, None)

    (entry,) = page.entries
    assert entry.comment is comment
    assert entry.actor is helper
    assert entry.description == "removed a comment"
    assert entry.reason == "off topic"
    calls.list_mod_actions.assert_awaited_once_with(
        session,
        limit=MOD_LOG_PER_PAGE,
        actions=frozenset({ModAction.COMMENT_REMOVED, ModAction.COMMENT_UNREMOVED}),
        after=None,
        before=None,
    )


async def test_mod_log_describes_distinguish_from_entry(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    entry = _log_row(action="comment_distinguished", details={"as": "admin"}, comment=comment)
    calls.list_mod_actions.return_value = (
        [_mod_row(action="comment_distinguished", post=comment.post, entry=entry, comment=comment)],
        None,
        None,
    )

    page = await service.mod_log(make_viewer(Grant.DISTINGUISH), None, None)

    (line,) = page.entries
    assert line.description == "marked a comment as official (Admin)"
    assert line.comment is comment
    assert line.redact_slug is None
    calls.list_mod_actions.assert_awaited_once_with(
        session,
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


async def test_mod_log_move(service: ModLogService, calls: SimpleNamespace, post: Post) -> None:
    entry = _log_row(action="post_moved", details=MOVE_DETAILS)
    calls.list_mod_actions.return_value = (
        [_mod_row(action="post_moved", reason="wrong group", post=post, entry=entry)],
        None,
        None,
    )

    page = await service.mod_log(make_viewer(Grant.POST_MOVE), None, None)

    (line,) = page.entries
    assert line.description == "moved the post from ~anime to ~manga"
    assert line.reason == "wrong group"
    assert line.redact_slug is None


# redaction


def _locked_entry(*, action: str = "post_title_edited", redacted: bool = False) -> PostLogEntry:
    """Return entry 21, about SomeOne's post 1."""
    entry = _log_row(
        action=action, details={"old": "Old words", "new": "New words"}, redacted=redacted
    )
    entry.id = 21
    entry.post = make_post(id=1, user=make_user(id=3))
    return entry


async def _redact(service: ModLogService, reason: str = "") -> PostLogEntry:
    return await service.redact(actor=ADMIN, slug="ent111", reason=reason, origin=ORIGIN)


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("reason", "stored"), [("", None), ("  Doxxing  ", "Doxxing")], ids=["no-reason", "reason"]
)
async def test_redact(
    service: ModLogService,
    session: MagicMock,
    calls: SimpleNamespace,
    reason: str,
    stored: str | None,
) -> None:
    entry = _locked_entry()
    calls.lock_post_log_entry.return_value = entry
    order = MagicMock()
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    assert await _redact(service, reason) is entry

    calls.lock_post_log_entry.assert_awaited_once_with(session, "ent111")
    assert entry.details == {}
    assert entry.redacted_at is not None
    assert entry.redacted_by_id == 1
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.LOG_REDACTED,
            actor_id=1,
            post_id=1,
            post_log_entry_id=21,
            reason=stored,
        ),
        call.record_audit_event(
            session,
            action=AuditAction.LOG_REDACTED,
            origin=ORIGIN,
            actor_id=1,
            target_user_id=3,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_redact_already_redacted(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace
) -> None:
    entry = _locked_entry(redacted=True)
    calls.lock_post_log_entry.return_value = entry

    assert await _redact(service) is entry

    assert entry.redacted_at == AT
    _nothing_written(session, calls)


async def test_redact_unknown(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_post_log_entry.return_value = None

    with pytest.raises(PostLogEntryNotFound):
        await _redact(service)
    _nothing_written(session, calls)


async def test_redact_action_not_redactable(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_post_log_entry.return_value = _locked_entry(action="post_removed")

    with pytest.raises(PostLogEntryNotFound):
        await _redact(service)
    _nothing_written(session, calls)


async def test_redact_reason_too_long(
    service: ModLogService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _redact(service, "x" * 501)
    calls.lock_post_log_entry.assert_not_awaited()
    _nothing_written(session, calls)
