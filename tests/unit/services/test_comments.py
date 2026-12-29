from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Unpack
from unittest.mock import MagicMock, call

import pytest

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.errors import Banned
from endless_moe.models import Comment, CommentEdit, Post, PostEdit
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.services import comments as comment_service_module
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import (
    BLANK_TEXT,
    CommentEditInvalid,
    CommentInvalid,
    CommentsClosed,
    CommentService,
    CommentsLocked,
    NotCommentAuthor,
    Thread,
)
from tests.unit.builders import (
    CommentFields,
    make_comment,
    make_post,
    make_user,
    make_viewer,
)
from tests.unit.mocks import patch_calls

VIEWER = make_viewer(id=7)
BANNED = make_viewer(id=7, banned=True)
ADMIN = make_viewer(id=1, is_admin=True)
LAST_VISIT = datetime(2026, 12, 1, tzinfo=UTC)
DELETED_AT = datetime(2026, 10, 20, tzinfo=UTC)
REMOVED_AT = datetime(2026, 11, 18, tzinfo=UTC)
LOCKED_AT = datetime(2026, 11, 19, tzinfo=UTC)
AFTER_GRACE = timedelta(hours=1)
IN_GRACE = timedelta(minutes=1)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        comment_service_module,
        "add_comment_edit",
        "create_comment",
        "get_comment",
        "list_comment_edits",
        "list_comments",
        "list_post_edits",
        "list_group_paths",
        "render_markdown",
        "build_tree",
        "prune_hidden",
        "flatten_tree",
        "visit_marks",
        "close_open_reports",
        "refresh_post_activity",
        "notify_comment",
        "sync_comment_mentions",
    )
    calls.create_comment.return_value = make_comment(id=12, slug="m4y8rb", text="Hi")
    calls.get_comment.return_value = make_comment(id=11, slug="k3x9qa")
    calls.list_comments.return_value = []
    calls.list_comment_edits.return_value = {}
    calls.list_post_edits.return_value = []
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.build_tree.return_value = []
    calls.prune_hidden.return_value = []
    calls.flatten_tree.return_value = []
    calls.visit_marks.return_value = (set(), set())
    calls.close_open_reports.return_value = 0
    calls.refresh_post_activity.return_value = None
    calls.notify_comment.return_value = None
    calls.sync_comment_mentions.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> CommentService:
    return CommentService(session, Settings(database_url="", redis_url=""))


async def _submit(
    service: CommentService,
    post: Post,
    *,
    actor: Viewer = VIEWER,
    parent_slug: str | None = None,
    text: str = "Hi",
    tags: str = "",
) -> Comment:
    return await service.submit(
        actor=actor, post=post, parent_slug=parent_slug, text=text, tags=tags
    )


async def test_submit_top_level(
    service: CommentService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3)
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(calls.notify_comment, "notify_comment")
    order.attach_mock(session.commit, "commit")

    comment = await _submit(service, post, text="one\r\ntwo\r\n", tags="NSFW\r\nSpoilers.Frieren")

    assert comment is calls.create_comment.return_value
    calls.get_comment.assert_not_awaited()
    calls.create_comment.assert_awaited_once_with(
        session,
        post=post,
        user_id=7,
        parent=None,
        text="one\ntwo",
        tags=["nsfw", "spoiler.frieren"],
    )
    calls.list_group_paths.assert_awaited_once_with(session)
    assert order.mock_calls == [
        call.render_markdown("Hi", "comment-m4y8rb", {"anime"}),
        call.refresh_post_activity(session, {3}),
        call.notify_comment(session, comment=comment, post=post, parent=None),
        call.commit(),
    ]
    assert comment.text_html == "<p>html</p>"


async def test_submit_banned(service: CommentService, calls: SimpleNamespace, post: Post) -> None:
    with pytest.raises(Banned):
        await _submit(service, post, actor=BANNED, parent_slug="k3x9qa")

    calls.get_comment.assert_not_awaited()
    calls.create_comment.assert_not_awaited()


async def test_submit_reply(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    parent = make_comment(id=11, slug="k3x9qa")
    calls.get_comment.return_value = parent
    order = MagicMock()
    order.attach_mock(calls.create_comment, "create_comment")
    order.attach_mock(calls.notify_comment, "notify_comment")
    order.attach_mock(session.commit, "commit")

    comment = await _submit(service, post, parent_slug="K3X9QA")

    # `with_users` because the parent's author is notified
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", with_users=True)
    assert order.mock_calls == [
        call.create_comment(session, post=post, user_id=7, parent=parent, text="Hi", tags=[]),
        call.notify_comment(session, comment=comment, post=post, parent=parent),
        call.commit(),
    ]


async def test_submit_unknown_parent(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = None

    # refused before the fields are checked
    with pytest.raises(CommentNotFound) as caught:
        await _submit(service, post, parent_slug="gone12", text="")

    assert caught.value.slug == "gone12"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("text", ["", "   ", "\r\n\r\n"])
async def test_submit_blank_text(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post, text: str
) -> None:
    calls.get_comment.return_value = make_comment(slug="k3x9qa")

    with pytest.raises(CommentInvalid) as caught:
        await _submit(service, post, parent_slug="K3X9QA", text=text, tags="NSFW")

    # the parent's stored slug, not the submitted one
    assert caught.value.parent_slug == "k3x9qa"
    assert caught.value.errors == {"text": BLANK_TEXT}
    assert caught.value.values == {"text": "", "tags": "nsfw"}
    calls.create_comment.assert_not_awaited()
    calls.notify_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_collects_errors(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    tags = "\n".join(f"Tag {n}" for n in range(11))

    with pytest.raises(CommentInvalid) as caught:
        await _submit(service, post, text="x" * (TEXT_MAX_LENGTH + 1), tags=tags)

    assert caught.value.parent_slug is None
    assert set(caught.value.errors) == {"text", "tags"}
    assert caught.value.values["tags"] == "\n".join(f"tag {n}" for n in range(11))
    calls.create_comment.assert_not_awaited()
    calls.notify_comment.assert_not_awaited()


async def test_submit_other_tag(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    with pytest.raises(CommentInvalid) as caught:
        await _submit(service, post, tags="Spoiler\nNews")

    assert caught.value.errors == {"tags": "Comments can only have spoiler and NSFW tags."}
    assert caught.value.values == {"text": "Hi", "tags": "spoiler\nnews"}
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_on_deleted_post(
    service: CommentService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(deleted_at=DELETED_AT)

    # refused before the fields are checked
    with pytest.raises(CommentsClosed):
        await _submit(service, post, text="")

    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("actor", "values"),
    [
        (VIEWER, {"deleted_at": DELETED_AT}),
        # an admin can see a deleted comment but still can't reply to it
        (ADMIN, {"deleted_at": DELETED_AT}),
        (VIEWER, {"removed_at": REMOVED_AT}),
    ],
    ids=["deleted", "deleted, admin", "removed"],
)
async def test_submit_reply_to_hidden_refused(
    service: CommentService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    actor: Viewer,
    values: dict[str, Any],
) -> None:
    calls.get_comment.return_value = make_comment(
        slug="k3x9qa", user=make_user(id=8), text="x", **values
    )

    # refused before the fields are checked
    with pytest.raises(CommentNotFound) as caught:
        await _submit(service, post, actor=actor, parent_slug="K3X9QA", text="")

    assert caught.value.slug == "K3X9QA"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "actor", [VIEWER, make_viewer(Grant.COMMENT_REMOVE, id=5)], ids=["author", "holder"]
)
async def test_submit_reply_to_removed(
    service: CommentService, calls: SimpleNamespace, post: Post, actor: Viewer
) -> None:
    parent = make_comment(user=make_user(id=7), removed_at=REMOVED_AT)
    calls.get_comment.return_value = parent

    await _submit(service, post, actor=actor, parent_slug="cmt123")

    assert calls.create_comment.await_args.kwargs["parent"] is parent


@pytest.mark.parametrize("parent_slug", [None, "K3X9QA"], ids=["top level", "reply"])
async def test_submit_post_locked(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, parent_slug: str | None
) -> None:
    post = make_post(slug="abc12", locked_at=LOCKED_AT)

    # refused before the fields are checked
    with pytest.raises(CommentsLocked) as caught:
        await _submit(service, post, parent_slug=parent_slug, text="")

    assert caught.value.slug == "abc12"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "actor",
    [make_viewer(Grant.POST_LOCK, id=8), make_viewer(Grant.ALL, id=8), ADMIN],
    ids=["holder", "all", "admin"],
)
async def test_submit_post_locked_holder(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    await _submit(service, make_post(locked_at=LOCKED_AT), actor=actor)

    calls.create_comment.assert_awaited_once()
    session.commit.assert_awaited_once()


async def test_submit_parent_locked(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = make_comment(slug="k3x9qa", locked_at=LOCKED_AT)

    # refused before the fields are checked
    with pytest.raises(CommentsLocked) as caught:
        await _submit(service, post, parent_slug="K3X9QA", text="")

    assert caught.value.slug == "k3x9qa"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "actor", [make_viewer(Grant.COMMENT_LOCK, id=8), ADMIN], ids=["holder", "admin"]
)
async def test_submit_parent_locked_holder(
    service: CommentService, calls: SimpleNamespace, post: Post, actor: Viewer
) -> None:
    parent = make_comment(locked_at=LOCKED_AT)
    calls.get_comment.return_value = parent

    await _submit(service, post, actor=actor, parent_slug="cmt123")

    assert calls.create_comment.await_args.kwargs["parent"] is parent


async def test_submit_child_of_locked_allowed(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    # the lock blocks replies to the locked comment only, not to comments under it
    child = make_comment(id=12, parent_id=11)
    calls.get_comment.return_value = child

    await _submit(service, post, parent_slug="cmt123")

    assert calls.create_comment.await_args.kwargs["parent"] is child


@pytest.mark.parametrize("grant", [Grant.POST_LOCK, Grant.COMMENT_LOCK])
async def test_submit_both_locks_need_both_grants(
    service: CommentService, calls: SimpleNamespace, grant: Grant
) -> None:
    calls.get_comment.return_value = make_comment(locked_at=LOCKED_AT)

    with pytest.raises(CommentsLocked):
        await _submit(
            service,
            make_post(locked_at=LOCKED_AT),
            actor=make_viewer(grant, id=5),
            parent_slug="cmt123",
        )

    calls.create_comment.assert_not_awaited()


async def test_submit_both_locks_with_both_grants(
    service: CommentService, calls: SimpleNamespace
) -> None:
    calls.get_comment.return_value = make_comment(locked_at=LOCKED_AT)

    await _submit(
        service,
        make_post(locked_at=LOCKED_AT),
        actor=make_viewer(Grant.POST_LOCK, Grant.COMMENT_LOCK, id=5),
        parent_slug="cmt123",
    )

    calls.create_comment.assert_awaited_once()


async def test_submit_reply_to_removed_before_lock(
    service: CommentService, calls: SimpleNamespace
) -> None:
    # the user can't see the removed parent, so it's not found even though it's locked too
    calls.get_comment.return_value = make_comment(
        user=make_user(id=8), removed_at=REMOVED_AT, locked_at=LOCKED_AT
    )

    with pytest.raises(CommentNotFound):
        await _submit(service, make_post(locked_at=LOCKED_AT), parent_slug="cmt123")


async def test_thread_stored_html_skips_group_paths(
    service: CommentService, calls: SimpleNamespace
) -> None:
    post = make_post(text="x", text_html="<p>stored post</p>")
    comments = [make_comment(id=1, text="x", text_html="<p>stored</p>")]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, None)

    assert thread.text_html == "<p>stored post</p>"
    calls.build_tree.assert_called_once_with(comments, {1: "<p>stored</p>"}, {})
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_thread_live_renders_once(
    service: CommentService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(slug="abc12", text="post text")
    comments = [
        make_comment(id=1, slug="k3x9qa", text="first"),
        make_comment(id=2, slug="m4y8rb", text="second"),
    ]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, None)

    calls.list_group_paths.assert_awaited_once_with(session)
    assert calls.render_markdown.call_args_list == [
        call("post text", "post-abc12", {"anime"}),
        call("first", "comment-k3x9qa", {"anime"}),
        call("second", "comment-m4y8rb", {"anime"}),
    ]
    assert thread.text_html == "<p>html</p>"
    calls.build_tree.assert_called_once_with(comments, {1: "<p>html</p>", 2: "<p>html</p>"}, {})
    # the rendered HTML isn't stored
    assert post.text_html is None
    assert all(c.text_html is None for c in comments)
    session.commit.assert_not_awaited()


async def test_thread_logged_out_without_text(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    thread = await service.thread(post, None)

    assert thread.text_html is None
    calls.list_group_paths.assert_not_awaited()
    calls.list_post_edits.assert_not_awaited()
    calls.list_comment_edits.assert_not_awaited()
    assert thread.post_edits == []
    calls.build_tree.assert_called_once_with([], {}, {})


async def test_thread_tokens_and_count(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comments = [
        make_comment(id=1, text_html="<p>a</p>"),
        make_comment(id=2, text_html="<p>b</p>"),
    ]
    roots = [CommentNode(comments[0], "<p>a</p>")]
    pruned = [CommentNode(comments[1], "<p>b</p>")]
    tokens = [TreeToken("comment_start", roots[0]), TreeToken("comment_end")]
    calls.list_comments.return_value = comments
    calls.build_tree.return_value = roots
    calls.prune_hidden.return_value = pruned
    calls.flatten_tree.return_value = tokens

    thread = await service.thread(post, None)

    calls.list_comments.assert_awaited_once_with(session, post)
    calls.prune_hidden.assert_called_once_with(roots, set())
    calls.flatten_tree.assert_called_once_with(pruned, new=set(), collapsed=set())
    calls.visit_marks.assert_not_called()
    assert thread == Thread(None, tokens, 2)


async def test_thread_marks_since_last_visit(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    viewer = make_viewer(id=7, preferences=Preferences(collapse_old_comments=False))
    calls.visit_marks.return_value = ({2, 5}, {9})

    thread = await service.thread(post, viewer, last_visit=LAST_VISIT)

    calls.visit_marks.assert_called_once_with(
        calls.prune_hidden.return_value, since=LAST_VISIT, viewer_id=7, collapse=False
    )
    calls.flatten_tree.assert_called_once_with(
        calls.prune_hidden.return_value, new={2, 5}, collapsed={9}
    )
    assert thread.new_count == 2


async def test_thread_no_last_visit_no_marks(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    thread = await service.thread(post, VIEWER, last_visit=None)

    calls.visit_marks.assert_not_called()
    calls.flatten_tree.assert_called_once_with(
        calls.prune_hidden.return_value, new=set(), collapsed=set()
    )
    assert thread.new_count == 0


async def test_thread_hides_deleted_comment_with_replies(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    comments = [
        make_comment(id=1, text="gone", text_html="<p>gone</p>", deleted_at=DELETED_AT),
        make_comment(id=2, parent_id=1, text="reply", text_html="<p>reply</p>"),
    ]
    calls.list_comments.return_value = comments

    await service.thread(post, None)

    # None because it only shows as a placeholder for its reply
    calls.build_tree.assert_called_once_with(comments, {1: None, 2: "<p>reply</p>"}, {})
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, set())


async def test_thread_prunes_fully_deleted_branch(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    comments = [
        make_comment(id=1, text="gone", deleted_at=DELETED_AT),
        make_comment(id=2, parent_id=1, text="also gone", deleted_at=DELETED_AT),
    ]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, None)

    calls.build_tree.assert_called_once_with(comments, {1: None, 2: None}, {})
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, set())
    calls.flatten_tree.assert_called_once_with(
        calls.prune_hidden.return_value, new=set(), collapsed=set()
    )
    # group paths are only needed for rendering
    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert thread.count == 0


@pytest.mark.parametrize(
    ("viewer", "noticed"),
    [
        # their own admin-deleted comment only
        (VIEWER, {2}),
        (make_viewer(Grant.COMMENT_REMOVE, id=8), {2, 3}),
        (make_viewer(id=8), set()),
        (make_viewer(Grant.COMMENT_LOCK, id=8), set()),
        (None, set()),
    ],
    ids=["author", "holder", "member", "other grant", "logged out"],
)
async def test_thread_keeps_noticed_admin_deleted(
    service: CommentService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer | None,
    noticed: set[int],
) -> None:
    author = make_user(id=7)
    calls.list_comments.return_value = [
        make_comment(id=1, user=author, deleted_at=DELETED_AT),
        make_comment(id=2, user=author, deleted_at=DELETED_AT, admin_deleted=True),
        make_comment(id=3, user=make_user(id=9), deleted_at=DELETED_AT, admin_deleted=True),
    ]

    await service.thread(post, viewer)

    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, noticed)


async def test_thread_admin_sees_deleted_branch(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    comments = [
        make_comment(id=1, slug="k3x9qa", text="gone", deleted_at=DELETED_AT),
        make_comment(id=2, slug="m4y8rb", parent_id=1, text="also gone", deleted_at=DELETED_AT),
    ]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, ADMIN)

    calls.build_tree.assert_called_once_with(comments, {1: "<p>html</p>", 2: "<p>html</p>"}, {})
    assert calls.render_markdown.call_args_list == [
        call("gone", "comment-k3x9qa", {"anime"}),
        call("also gone", "comment-m4y8rb", {"anime"}),
    ]
    assert thread.count == 0


async def test_thread_admin_purged_comment_is_placeholder(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    comments = [
        make_comment(id=1, text=None, text_html=None, deleted_at=DELETED_AT),
        make_comment(id=2, parent_id=1, text="reply", text_html="<p>reply</p>"),
    ]
    calls.list_comments.return_value = comments

    await service.thread(post, ADMIN)

    calls.build_tree.assert_called_once_with(comments, {1: None, 2: "<p>reply</p>"}, {})
    calls.render_markdown.assert_not_called()


@pytest.mark.parametrize("text_html", [None, "<p>secret text</p>"], ids=["live", "stored"])
async def test_thread_deleted_post_hidden(
    service: CommentService, calls: SimpleNamespace, text_html: str | None
) -> None:
    post = make_post(text="secret text", text_html=text_html, deleted_at=DELETED_AT)

    thread = await service.thread(post, None)

    assert thread.post_hidden
    assert thread.text_html is None
    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()


async def test_thread_deleted_post_admin(service: CommentService, calls: SimpleNamespace) -> None:
    post = make_post(slug="abc12", text="secret text", deleted_at=DELETED_AT)

    thread = await service.thread(post, ADMIN)

    assert not thread.post_hidden
    assert thread.text_html == "<p>html</p>"
    calls.render_markdown.assert_called_once_with("secret text", "post-abc12", {"anime"})


async def test_thread_purged_post_admin(service: CommentService, calls: SimpleNamespace) -> None:
    post = make_post(title=None, text=None, deleted_at=DELETED_AT)

    thread = await service.thread(post, ADMIN)

    assert thread.post_hidden
    assert thread.text_html is None


@pytest.mark.parametrize("viewer", [None, ADMIN], ids=["logged out", "admin"])
@pytest.mark.parametrize(
    "values",
    [{"deleted_at": DELETED_AT}, {"removed_at": REMOVED_AT}],
    ids=["deleted", "removed"],
)
async def test_thread_count(
    service: CommentService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer | None,
    values: dict[str, Any],
) -> None:
    calls.list_comments.return_value = [
        make_comment(id=1, **values),
        make_comment(id=2),
        make_comment(id=3),
    ]

    thread = await service.thread(post, viewer)

    assert thread.count == 2


@pytest.mark.parametrize(
    ("viewer", "text_html"),
    [
        # the other remove grant doesn't show removed comments
        (make_viewer(Grant.POST_REMOVE, id=8), None),
        (VIEWER, "<p>removed</p>"),
        (make_viewer(Grant.COMMENT_REMOVE, id=8), "<p>removed</p>"),
    ],
    ids=["post grant", "author", "holder"],
)
async def test_thread_removed_comment(
    service: CommentService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer,
    text_html: str | None,
) -> None:
    comments = [
        make_comment(id=1, user=make_user(id=7), text_html="<p>removed</p>", removed_at=REMOVED_AT)
    ]
    calls.list_comments.return_value = comments

    await service.thread(post, viewer)

    calls.build_tree.assert_called_once_with(comments, {1: text_html}, {})


@pytest.mark.parametrize(
    ("viewer", "text_html"),
    [(make_viewer(Grant.COMMENT_REMOVE, id=8), None), (ADMIN, "<p>removed</p>")],
    ids=["holder", "admin"],
)
async def test_thread_removed_and_deleted(
    service: CommentService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer,
    text_html: str | None,
) -> None:
    comments = [
        make_comment(id=1, text_html="<p>removed</p>", removed_at=REMOVED_AT, deleted_at=DELETED_AT)
    ]
    calls.list_comments.return_value = comments

    await service.thread(post, viewer)

    calls.build_tree.assert_called_once_with(comments, {1: text_html}, {})


async def test_thread_removed_post_hidden(service: CommentService, calls: SimpleNamespace) -> None:
    post = make_post(
        user=make_user(id=7), text="body", text_html="<p>body</p>", removed_at=REMOVED_AT
    )
    comments = [make_comment(id=2, text_html="<p>b</p>")]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, make_viewer(Grant.COMMENT_REMOVE, id=8))

    assert thread.post_hidden
    assert thread.text_html is None
    # comments on a removed post are still shown
    calls.build_tree.assert_called_once_with(comments, {2: "<p>b</p>"}, {})


async def test_thread_removed_post_visible_to_author(
    service: CommentService, calls: SimpleNamespace
) -> None:
    post = make_post(
        user=make_user(id=7), text="body", text_html="<p>body</p>", removed_at=REMOVED_AT
    )

    thread = await service.thread(post, VIEWER)

    assert not thread.post_hidden
    assert thread.text_html == "<p>body</p>"


async def test_thread_admin_loads_edits(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comments = [make_comment(id=1, text_html="<p>a</p>")]
    calls.list_comments.return_value = comments
    post_edits = [PostEdit(id=1, post_id=post.id)]
    comment_edits = {1: [CommentEdit(id=2, comment_id=1)]}
    calls.list_post_edits.return_value = post_edits
    calls.list_comment_edits.return_value = comment_edits

    thread = await service.thread(post, ADMIN)

    calls.list_post_edits.assert_awaited_once_with(session, post)
    calls.list_comment_edits.assert_awaited_once_with(session, post)
    assert thread.post_edits is post_edits
    calls.build_tree.assert_called_once_with(comments, {1: "<p>a</p>"}, comment_edits)


async def test_thread_versions_admin_only(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    thread = await service.thread(post, make_viewer(Grant.ALL, id=8))

    calls.list_post_edits.assert_not_awaited()
    calls.list_comment_edits.assert_not_awaited()
    assert thread.post_edits == []


async def test_comment_html_stored(service: CommentService, calls: SimpleNamespace) -> None:
    comment = make_comment(text_html="<p>stored</p>")

    assert await service.comment_html(comment, VIEWER) == "<p>stored</p>"
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_comment_html_live(
    service: CommentService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(slug="k3x9qa", text="words")

    assert await service.comment_html(comment, VIEWER) == "<p>html</p>"
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("words", "comment-k3x9qa", {"anime"})
    # the rendered HTML isn't stored
    assert comment.text_html is None
    session.commit.assert_not_awaited()


async def test_comment_html_hidden(service: CommentService, calls: SimpleNamespace) -> None:
    comment = make_comment(user=make_user(id=8), text_html="<p>removed</p>", removed_at=REMOVED_AT)

    assert await service.comment_html(comment, VIEWER) is None
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


@pytest.mark.parametrize("actor", [VIEWER, BANNED], ids=["author", "banned"])
async def test_delete_comment(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    post = make_post(id=3)
    comment = make_comment(id=11, user=make_user(id=7))
    calls.get_comment.return_value = comment
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")

    assert await service.delete_comment(actor=actor, post=post, slug="K3X9QA") is comment

    # the lock makes a concurrent report wait and then see the comment as deleted
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", lock=True)
    assert comment.deleted_at is not None
    assert not comment.admin_deleted
    assert order.mock_calls == [
        call.close_open_reports(
            session,
            comment_id=11,
            outcome=ReportOutcome.DELETED,
            closed_by_id=None,
            at=comment.deleted_at,
        ),
        call.refresh_post_activity(session, {3}),
        call.commit(),
    ]


async def test_delete_comment_in_locked_post(
    service: CommentService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(locked_at=LOCKED_AT)
    comment = make_comment(user=make_user(id=7), locked_at=LOCKED_AT)
    calls.get_comment.return_value = comment

    await service.delete_comment(actor=VIEWER, post=post, slug="cmt123")

    assert comment.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_comment_unknown(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.delete_comment(actor=VIEWER, post=post, slug="gone12")

    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("deleted_at", "error", "message"),
    [
        (None, NotCommentAuthor, "not the author of comment k3x9qa"),
        # `NotCommentAuthor` would confirm that it exists
        (DELETED_AT, CommentNotFound, "no comment K3X9QA"),
    ],
    ids=["live", "deleted"],
)
async def test_delete_comment_not_author(
    service: CommentService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    deleted_at: datetime | None,
    error: type[Exception],
    message: str,
) -> None:
    comment = make_comment(slug="k3x9qa", user=make_user(id=8), deleted_at=deleted_at)
    calls.get_comment.return_value = comment

    with pytest.raises(error) as caught:
        await service.delete_comment(actor=VIEWER, post=post, slug="K3X9QA")

    assert str(caught.value) == message
    assert comment.deleted_at == deleted_at
    calls.close_open_reports.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_comment_already_deleted(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = make_comment(user=make_user(id=7), deleted_at=DELETED_AT)
    calls.get_comment.return_value = comment

    assert await service.delete_comment(actor=VIEWER, post=post, slug="cmt123") is comment

    assert comment.deleted_at == DELETED_AT
    calls.close_open_reports.assert_not_awaited()
    calls.refresh_post_activity.assert_not_awaited()
    session.commit.assert_not_awaited()


def _own_comment(*, age: timedelta, **values: Unpack[CommentFields]) -> Comment:
    """Return a comment by `VIEWER`, written `age` ago."""
    defaults: CommentFields = {
        "slug": "k3x9qa",
        "user": make_user(id=7),
        "text": "old words",
        "text_html": "<p>stored</p>",
        "tags": ["spoiler"],
        "created_at": datetime.now(UTC) - age,
    }
    return make_comment(**(defaults | values))


async def _edit_comment(
    service: CommentService, post: Post, *, text: str = "new words", tags: str = "spoiler"
) -> Comment:
    return await service.edit_comment(actor=VIEWER, post=post, slug="K3X9QA", text=text, tags=tags)


async def test_edit_comment_text_after_grace(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment
    # the comment's text at the time of each call
    saved: list[str | None] = []
    synced: list[str | None] = []
    calls.add_comment_edit.side_effect = lambda *_, **__: saved.append(comment.text)
    calls.sync_comment_mentions.side_effect = lambda *_, **__: synced.append(comment.text)
    order = MagicMock()
    order.attach_mock(calls.add_comment_edit, "add_comment_edit")
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.sync_comment_mentions, "sync_comment_mentions")
    order.attach_mock(session.commit, "commit")

    assert await _edit_comment(service, post) is comment

    # `with_users` because the comment renders with its author and remover
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", lock=True, with_users=True)
    assert saved == ["old words"]
    assert synced == ["new words"]
    assert comment.edited_at is not None
    assert abs(datetime.now(UTC) - comment.edited_at) < timedelta(minutes=1)
    assert order.mock_calls == [
        call.add_comment_edit(session, comment, at=comment.edited_at),
        call.render_markdown("new words", "comment-k3x9qa", {"anime"}),
        call.sync_comment_mentions(session, comment=comment),
        call.commit(),
    ]
    assert comment.text == "new words"
    assert comment.text_html == "<p>html</p>"


async def test_edit_comment_text_in_grace(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = _own_comment(age=IN_GRACE)
    calls.get_comment.return_value = comment

    await _edit_comment(service, post)

    calls.add_comment_edit.assert_not_called()
    assert comment.edited_at is None
    assert comment.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_edit_comment_uses_configured_grace(
    session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    service = CommentService(
        session, Settings(database_url="", redis_url="", edit_grace_seconds=30)
    )
    comment = _own_comment(age=IN_GRACE)
    calls.get_comment.return_value = comment

    await _edit_comment(service, post)

    calls.add_comment_edit.assert_called_once_with(session, comment, at=comment.edited_at)
    assert comment.edited_at is not None


async def test_edit_comment_tags_only_after_grace(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment

    await _edit_comment(service, post, text="old words", tags="Spoiler.Frieren")

    calls.add_comment_edit.assert_called_once()
    assert comment.edited_at is None
    assert comment.tags == ["spoiler.frieren"]
    assert comment.text_html == "<p>stored</p>"
    calls.render_markdown.assert_not_called()
    calls.sync_comment_mentions.assert_not_awaited()
    session.commit.assert_awaited_once_with()


async def test_edit_comment_normalized_same_is_noop(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE, text="hi")
    calls.get_comment.return_value = comment

    assert await _edit_comment(service, post, text="hi  \r\n", tags="Spoiler\nspoiler") is comment

    calls.add_comment_edit.assert_not_called()
    assert comment.edited_at is None
    calls.sync_comment_mentions.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_edit_comment_blank(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = _own_comment(age=AFTER_GRACE)

    with pytest.raises(CommentEditInvalid) as caught:
        await _edit_comment(service, post, text=" \n ", tags="Spoiler.Frieren")

    assert caught.value.slug == "k3x9qa"
    assert caught.value.errors == {"text": BLANK_TEXT}
    assert caught.value.values == {"text": "", "tags": "spoiler.frieren"}
    session.commit.assert_not_awaited()


async def test_edit_comment_collects_errors(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = _own_comment(age=AFTER_GRACE)
    tags = "\n".join(f"tag {n}" for n in range(11))

    with pytest.raises(CommentEditInvalid) as caught:
        await _edit_comment(service, post, text="x" * (TEXT_MAX_LENGTH + 1), tags=tags)

    assert set(caught.value.errors) == {"text", "tags"}
    session.commit.assert_not_awaited()


async def test_edit_comment_adds_other_tag(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment

    with pytest.raises(CommentEditInvalid) as caught:
        await _edit_comment(service, post, tags="spoiler\nNews")

    assert caught.value.errors == {"tags": "Comments can only have spoiler and NSFW tags."}
    assert caught.value.values == {"text": "new words", "tags": "spoiler\nnews"}
    assert caught.value.saved_tags == ["spoiler"]
    assert comment.tags == ["spoiler"]
    session.commit.assert_not_awaited()


async def test_edit_comment_keeps_other_tag(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE, tags=["news"])
    calls.get_comment.return_value = comment

    await _edit_comment(service, post, tags="news")

    assert comment.text == "new words"
    assert comment.tags == ["news"]
    session.commit.assert_awaited_once_with()


async def test_edit_comment_unknown(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await _edit_comment(service, post)

    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("author_id", "deleted_at", "error", "message"),
    [
        (8, None, NotCommentAuthor, "not the author of comment k3x9qa"),
        (7, DELETED_AT, CommentNotFound, "no comment K3X9QA"),
        # `NotCommentAuthor` would confirm that it exists
        (8, DELETED_AT, CommentNotFound, "no comment K3X9QA"),
    ],
    ids=["not author", "deleted", "deleted, not author"],
)
async def test_edit_comment_refused(
    service: CommentService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: Post,
    author_id: int,
    deleted_at: datetime | None,
    error: type[Exception],
    message: str,
) -> None:
    comment = _own_comment(age=AFTER_GRACE, user=make_user(id=author_id), deleted_at=deleted_at)
    calls.get_comment.return_value = comment

    with pytest.raises(error) as caught:
        await _edit_comment(service, post)

    assert str(caught.value) == message
    assert comment.text == "old words"
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("post_values", "comment_values"),
    [
        ({"deleted_at": DELETED_AT}, {"parent_id": 10}),
        ({"locked_at": LOCKED_AT}, {"locked_at": LOCKED_AT}),
    ],
    ids=["reply on deleted post", "locked"],
)
async def test_edit_comment_on_closed_post(
    service: CommentService,
    session: MagicMock,
    calls: SimpleNamespace,
    post_values: dict[str, Any],
    comment_values: dict[str, Any],
) -> None:
    comment = _own_comment(age=AFTER_GRACE, **comment_values)
    calls.get_comment.return_value = comment

    await _edit_comment(service, make_post(**post_values))

    assert comment.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_comment_source(
    service: CommentService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = make_comment(text="**hi**")

    assert await service.comment_source(post, "K3X9QA", None) == "**hi**"
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA")


@pytest.mark.parametrize(
    ("viewer", "values"),
    [
        (None, {"text": "body", "deleted_at": DELETED_AT}),
        (ADMIN, {"text": None, "deleted_at": DELETED_AT}),
        (None, {"text": "body", "removed_at": REMOVED_AT}),
        (make_viewer(Grant.POST_REMOVE, id=8), {"text": "body", "removed_at": REMOVED_AT}),
    ],
    ids=["deleted", "purged, admin", "removed, logged out", "removed, post grant"],
)
async def test_comment_source_hidden(
    service: CommentService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer | None,
    values: dict[str, Any],
) -> None:
    calls.get_comment.return_value = make_comment(slug="k3x9qa", user=make_user(id=7), **values)

    with pytest.raises(CommentNotFound) as caught:
        await service.comment_source(post, "K3X9QA", viewer)

    assert caught.value.slug == "K3X9QA"


@pytest.mark.parametrize(
    ("viewer", "values"),
    [
        (ADMIN, {"deleted_at": DELETED_AT}),
        (VIEWER, {"removed_at": REMOVED_AT}),
        (make_viewer(Grant.COMMENT_REMOVE, id=8), {"removed_at": REMOVED_AT}),
    ],
    ids=["deleted, admin", "removed, author", "removed, holder"],
)
async def test_comment_source_visible(
    service: CommentService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer,
    values: dict[str, Any],
) -> None:
    calls.get_comment.return_value = make_comment(user=make_user(id=7), text="body", **values)

    assert await service.comment_source(post, "cmt123", viewer) == "body"


async def test_comment_source_unknown(
    service: CommentService, calls: SimpleNamespace, post: Post
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.comment_source(post, "gone12", ADMIN)


async def test_comment_source_on_deleted_post(
    service: CommentService, calls: SimpleNamespace
) -> None:
    calls.get_comment.return_value = make_comment(text="body")

    assert await service.comment_source(make_post(deleted_at=DELETED_AT), "cmt123", None) == "body"
