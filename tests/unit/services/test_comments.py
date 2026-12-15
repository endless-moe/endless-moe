from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.errors import Banned
from endless_moe.models import Comment, CommentEdit, Post, PostEdit, User
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan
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

USER = User(id=7, username="MyUser")
VIEWER = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
PARENT = Comment(id=11, slug="k3x9qa", text="parent")
ADMIN = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)


def _banned() -> Viewer:
    user = Viewer(
        id=USER.id,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=ViewerBan(id=1, expires_at=None),
    )
    return user


_PATCHED = (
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


@dataclass
class Calls:
    """The functions `CommentService` calls, each replaced by an autospecced mock."""

    add_comment_edit: MagicMock
    create_comment: MagicMock
    get_comment: MagicMock
    list_comment_edits: MagicMock
    list_comments: MagicMock
    list_post_edits: MagicMock
    list_group_paths: MagicMock
    render_markdown: MagicMock
    build_tree: MagicMock
    prune_hidden: MagicMock
    flatten_tree: MagicMock
    visit_marks: MagicMock
    close_open_reports: MagicMock
    refresh_post_activity: MagicMock
    notify_comment: MagicMock
    sync_comment_mentions: MagicMock


@pytest.fixture
def post() -> Post:
    return Post(id=3, slug="abc12", title="Title")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(comment_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(comment_service_module, name, mock)
    calls = Calls(**mocks)
    calls.create_comment.return_value = Comment(id=12, slug="m4y8rb", text="Hi")
    calls.get_comment.return_value = PARENT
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
    return CommentService(cast(AsyncSession, session), Settings(database_url="", redis_url=""))


async def _submit(
    service: CommentService,
    post: Post,
    *,
    parent_slug: str | None = None,
    text: str = "Hi",
    tags: str = "",
) -> Comment:
    return await service.submit(
        actor=VIEWER, post=post, parent_slug=parent_slug, text=text, tags=tags
    )


async def test_submit_top_level(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(session.commit, "commit")

    comment = await _submit(service, post, text="one\r\ntwo\r\n", tags="Spoiler\r\nFrieren")

    assert comment is calls.create_comment.return_value
    calls.get_comment.assert_not_awaited()
    calls.create_comment.assert_awaited_once_with(
        session,
        post=post,
        user_id=7,
        parent=None,
        text="one\ntwo",
        tags=["spoiler", "frieren"],
    )
    calls.list_group_paths.assert_awaited_once_with(session)
    # the comment's text, as create_comment returned it, under the comment's id prefix
    assert order.mock_calls == [
        call.render_markdown("Hi", "comment-m4y8rb", {"anime"}),
        call.commit(),
    ]
    assert comment.text_html == "<p>html</p>"


async def test_submit_refreshes_post_activity(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    order = MagicMock()
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")

    await _submit(service, post)

    assert order.mock_calls == [call.refresh_post_activity(session, {3}), call.commit()]


async def test_submit_banned(service: CommentService, calls: Calls, post: Post) -> None:
    with pytest.raises(Banned):
        await service.submit(actor=_banned(), post=post, parent_slug="k3x9qa", text="Hi", tags="")

    calls.get_comment.assert_not_awaited()
    calls.create_comment.assert_not_awaited()


async def test_submit_reply(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    await _submit(service, post, parent_slug="K3X9QA")

    # with_users: the parent's author is notified
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", with_users=True)
    assert calls.create_comment.await_args is not None
    assert calls.create_comment.await_args.kwargs["parent"] is PARENT


async def test_submit_notifies_before_commit(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    order = MagicMock()
    order.attach_mock(calls.create_comment, "create_comment")
    order.attach_mock(calls.notify_comment, "notify_comment")
    order.attach_mock(session.commit, "commit")

    comment = await _submit(service, post, parent_slug="K3X9QA")

    assert [c[0] for c in order.mock_calls] == ["create_comment", "notify_comment", "commit"]
    calls.notify_comment.assert_awaited_once_with(
        session, comment=comment, post=post, parent=PARENT
    )


async def test_submit_top_level_notifies_without_parent(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = await _submit(service, post)

    calls.notify_comment.assert_awaited_once_with(session, comment=comment, post=post, parent=None)


async def test_submit_refused_does_not_notify(
    service: CommentService, calls: Calls, post: Post
) -> None:
    with pytest.raises(CommentInvalid):
        await _submit(service, post, text="")

    calls.notify_comment.assert_not_awaited()


async def test_submit_unknown_parent(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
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
    service: CommentService, session: MagicMock, calls: Calls, post: Post, text: str
) -> None:
    with pytest.raises(CommentInvalid) as caught:
        await _submit(service, post, parent_slug="K3X9QA", text=text, tags="a")

    # the parent's stored slug, not the submitted one
    assert caught.value.parent_slug == "k3x9qa"
    assert caught.value.errors == {"text": BLANK_TEXT}
    assert caught.value.values == {"text": "", "tags": "a"}
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_collects_errors(service: CommentService, calls: Calls, post: Post) -> None:
    tags = "\n".join(f"Tag {n}" for n in range(11))

    with pytest.raises(CommentInvalid) as caught:
        await _submit(service, post, text="x" * (TEXT_MAX_LENGTH + 1), tags=tags)

    assert caught.value.parent_slug is None
    assert set(caught.value.errors) == {"text", "tags"}
    assert caught.value.values["tags"] == "\n".join(f"tag {n}" for n in range(11))
    calls.create_comment.assert_not_awaited()


async def test_thread_stored_html_skips_group_paths(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.text = "x"
    post.text_html = "<p>stored post</p>"
    calls.list_comments.return_value = [
        Comment(id=1, slug="k3x9qa", text="x", text_html="<p>stored</p>")
    ]

    thread = await service.thread(post, None)

    assert thread.text_html == "<p>stored post</p>"
    calls.build_tree.assert_called_once_with(
        calls.list_comments.return_value, {1: "<p>stored</p>"}, {}
    )
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_thread_live_renders_once(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.text = "post text"
    comments = [
        Comment(id=1, slug="k3x9qa", text="first"),
        Comment(id=2, slug="m4y8rb", text="second"),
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
    # rendered for this view only
    assert post.text_html is None
    assert all(c.text_html is None for c in comments)
    session.commit.assert_not_awaited()


async def test_thread_post_without_text(service: CommentService, calls: Calls, post: Post) -> None:
    thread = await service.thread(post, None)

    assert thread.text_html is None
    calls.list_group_paths.assert_not_awaited()


async def test_comment_html_stored(service: CommentService, calls: Calls) -> None:
    comment = Comment(id=1, slug="k3x9qa", text="x", text_html="<p>stored</p>")

    assert await service.comment_html(comment, VIEWER) == "<p>stored</p>"
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_comment_html_live(service: CommentService, session: MagicMock, calls: Calls) -> None:
    comment = Comment(id=1, slug="k3x9qa", text="words")

    assert await service.comment_html(comment, VIEWER) == "<p>html</p>"
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("words", "comment-k3x9qa", {"anime"})
    # rendered for this view only
    assert comment.text_html is None
    session.commit.assert_not_awaited()


async def test_comment_html_hidden(service: CommentService, calls: Calls) -> None:
    comment = _removed_comment()

    assert await service.comment_html(comment, _holder(user_id=99)) is None
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_thread_tokens_and_count(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text="x", text_html="<p>a</p>"),
        Comment(id=2, slug="m4y8rb", text="x", text_html="<p>b</p>"),
    ]
    roots = [CommentNode(comments[0], "<p>a</p>")]
    tokens = [TreeToken("comment_start", roots[0]), TreeToken("comment_end")]
    calls.list_comments.return_value = comments
    pruned = [CommentNode(comments[1], "<p>b</p>")]
    calls.build_tree.return_value = roots
    calls.prune_hidden.return_value = pruned
    calls.flatten_tree.return_value = tokens

    thread = await service.thread(post, None)

    calls.list_comments.assert_awaited_once_with(session, post)
    calls.prune_hidden.assert_called_once_with(roots, set())
    calls.flatten_tree.assert_called_once_with(pruned, new=set(), collapsed=set())
    calls.visit_marks.assert_not_called()
    assert thread == Thread(None, tokens, 2)


LAST_VISIT = datetime(2026, 12, 1, tzinfo=UTC)


async def test_thread_marks_since_last_visit(
    service: CommentService, calls: Calls, post: Post
) -> None:
    viewer = Viewer(
        id=7,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=None,
        preferences=Preferences(collapse_old_comments=False),
    )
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
    service: CommentService, calls: Calls, post: Post
) -> None:
    thread = await service.thread(post, VIEWER, last_visit=None)

    calls.visit_marks.assert_not_called()
    calls.flatten_tree.assert_called_once_with(
        calls.prune_hidden.return_value, new=set(), collapsed=set()
    )
    assert thread.new_count == 0


DELETED_AT = datetime(2026, 10, 20, tzinfo=UTC)


async def test_delete_comment(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id)
    calls.get_comment.return_value = comment

    assert await service.delete_comment(actor=VIEWER, post=post, slug="K3X9QA") is comment

    assert comment.deleted_at is not None
    assert not comment.admin_deleted
    session.commit.assert_awaited_once_with()


async def test_delete_comment_refreshes_post_activity(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", user_id=USER.id)
    order = MagicMock()
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")

    await service.delete_comment(actor=VIEWER, post=post, slug="k3x9qa")

    assert order.mock_calls == [call.refresh_post_activity(session, {3}), call.commit()]


async def test_delete_comment_already_deleted_skips_refresh(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = Comment(
        id=11, slug="k3x9qa", user_id=USER.id, deleted_at=DELETED_AT
    )

    await service.delete_comment(actor=VIEWER, post=post, slug="k3x9qa")

    calls.refresh_post_activity.assert_not_awaited()


async def test_delete_comment_banned_allowed(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id)
    calls.get_comment.return_value = comment

    assert await service.delete_comment(actor=_banned(), post=post, slug="K3X9QA") is comment

    assert comment.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_comment_locks_row(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", user_id=USER.id)

    await service.delete_comment(actor=VIEWER, post=post, slug="K3X9QA")

    # a concurrent report waits for the delete, then sees the comment deleted
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", lock=True)


async def test_delete_comment_closes_reports(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id)
    calls.get_comment.return_value = comment
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(session.commit, "commit")

    await service.delete_comment(actor=VIEWER, post=post, slug="K3X9QA")

    assert order.mock_calls == [
        call.close_open_reports(
            session,
            comment_id=11,
            outcome=ReportOutcome.DELETED,
            closed_by_id=None,
            at=comment.deleted_at,
        ),
        call.commit(),
    ]


async def test_delete_comment_unknown(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.delete_comment(actor=VIEWER, post=post, slug="gone12")

    session.commit.assert_not_awaited()


async def test_delete_comment_not_author(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=8)
    calls.get_comment.return_value = comment

    with pytest.raises(NotCommentAuthor):
        await service.delete_comment(actor=VIEWER, post=post, slug="k3x9qa")

    assert comment.deleted_at is None
    calls.close_open_reports.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_comment_already_deleted_is_noop(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id, deleted_at=DELETED_AT)
    calls.get_comment.return_value = comment

    assert await service.delete_comment(actor=VIEWER, post=post, slug="k3x9qa") is comment

    assert comment.deleted_at == DELETED_AT
    calls.close_open_reports.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_on_deleted_post(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.deleted_at = DELETED_AT

    # refused before the fields are checked
    with pytest.raises(CommentsClosed):
        await _submit(service, post, text="")

    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_reply_to_deleted(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", deleted_at=DELETED_AT)

    # refused before the fields are checked
    with pytest.raises(CommentNotFound) as caught:
        await _submit(service, post, parent_slug="K3X9QA", text="")

    assert caught.value.slug == "K3X9QA"

    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_thread_hides_deleted_comment_with_replies(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text="gone", text_html="<p>gone</p>", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", parent_id=1, text="reply", text_html="<p>reply</p>"),
    ]
    calls.list_comments.return_value = comments

    await service.thread(post, None)

    # None is the placeholder; prune_hidden keeps it, as it has a visible reply
    calls.build_tree.assert_called_once_with(comments, {1: None, 2: "<p>reply</p>"}, {})
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, set())


async def test_thread_prunes_fully_deleted_branch(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text="gone", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", parent_id=1, text="also gone", deleted_at=DELETED_AT),
    ]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, None)

    calls.build_tree.assert_called_once_with(comments, {1: None, 2: None}, {})
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, set())
    calls.flatten_tree.assert_called_once_with(
        calls.prune_hidden.return_value, new=set(), collapsed=set()
    )
    # nothing visible is rendered, so group paths aren't looked up either
    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert thread.count == 0


async def test_thread_keeps_noticed_admin_deleted(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", user_id=USER.id, text="a", deleted_at=DELETED_AT),
        Comment(
            id=2,
            slug="m4y8rb",
            user_id=USER.id,
            text="b",
            deleted_at=DELETED_AT,
            admin_deleted=True,
        ),
        Comment(
            id=3, slug="n5z7sc", user_id=9, text="c", deleted_at=DELETED_AT, admin_deleted=True
        ),
    ]
    calls.list_comments.return_value = comments

    # the author: their own admin-deleted comment only
    await service.thread(post, VIEWER)
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, {2})

    # a holder of the remove grant: every admin-deleted comment
    calls.prune_hidden.reset_mock()
    await service.thread(post, _holder(Grant.COMMENT_REMOVE))
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, {2, 3})

    # another member, a holder of another grant, logged out: none
    for viewer in (_holder(), _holder(Grant.COMMENT_LOCK), None):
        calls.prune_hidden.reset_mock()
        await service.thread(post, viewer)
        calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value, set())


async def test_thread_admin_sees_deleted_branch(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text="gone", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", parent_id=1, text="also gone", deleted_at=DELETED_AT),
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
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text=None, text_html=None, deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", parent_id=1, text="reply", text_html="<p>reply</p>"),
    ]
    calls.list_comments.return_value = comments

    await service.thread(post, ADMIN)

    calls.build_tree.assert_called_once_with(comments, {1: None, 2: "<p>reply</p>"}, {})
    calls.render_markdown.assert_not_called()


async def test_thread_deleted_post_hidden(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.text = "secret text"
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, None)

    assert thread.post_hidden
    assert thread.text_html is None
    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()


async def test_thread_deleted_post_hidden_ignores_stored_html(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.text = "secret text"
    post.text_html = "<p>secret text</p>"
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, None)

    assert thread.text_html is None


async def test_thread_deleted_post_admin(service: CommentService, calls: Calls, post: Post) -> None:
    post.text = "secret text"
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, ADMIN)

    assert not thread.post_hidden
    assert thread.text_html == "<p>html</p>"
    calls.render_markdown.assert_called_once_with("secret text", "post-abc12", {"anime"})


async def test_thread_purged_post_admin(service: CommentService, calls: Calls, post: Post) -> None:
    post.title = None
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, ADMIN)

    assert thread.post_hidden
    assert thread.text_html is None


async def test_thread_count_excludes_deleted(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [
        Comment(id=1, slug="k3x9qa", text="x", text_html="<p>a</p>", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", text="x", text_html="<p>b</p>"),
        Comment(id=3, slug="p7q2wd", text="x", text_html="<p>c</p>"),
    ]

    for viewer in (None, ADMIN):
        thread = await service.thread(post, viewer)
        assert thread.count == 2


async def test_thread_count_excludes_removed(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [
        _removed_comment(1),
        Comment(id=2, slug="m4y8rb", text="x", text_html="<p>b</p>"),
    ]

    for viewer in (None, ADMIN):
        thread = await service.thread(post, viewer)
        assert thread.count == 1


def _own_comment(
    *, age: timedelta, text: str = "old words", tags: list[str] | None = None
) -> Comment:
    return Comment(
        id=11,
        slug="k3x9qa",
        user_id=USER.id,
        text=text,
        text_html="<p>stored</p>",
        tags=tags if tags is not None else ["spoiler"],
        created_at=datetime.now(UTC) - age,
    )


AFTER_GRACE = timedelta(hours=1)
IN_GRACE = timedelta(minutes=1)


async def _edit_comment(
    service: CommentService, post: Post, *, text: str = "new words", tags: str = "spoiler"
) -> Comment:
    return await service.edit_comment(actor=VIEWER, post=post, slug="K3X9QA", text=text, tags=tags)


async def test_edit_comment_text_after_grace(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment
    # the text the comment held when the version was saved
    saved: list[str | None] = []
    calls.add_comment_edit.side_effect = lambda *_, **__: saved.append(comment.text)
    order = MagicMock()
    order.attach_mock(calls.add_comment_edit, "add_comment_edit")
    order.attach_mock(session.commit, "commit")

    assert await _edit_comment(service, post) is comment

    # with_users: the comment renders with its author and remover
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", lock=True, with_users=True)
    assert saved == ["old words"]
    assert comment.edited_at is not None
    assert abs(datetime.now(UTC) - comment.edited_at) < timedelta(minutes=1)
    assert order.mock_calls == [
        call.add_comment_edit(session, comment, at=comment.edited_at),
        call.commit(),
    ]
    assert comment.text == "new words"
    calls.render_markdown.assert_called_once_with("new words", "comment-k3x9qa", {"anime"})
    assert comment.text_html == "<p>html</p>"


async def test_edit_comment_syncs_mentions_before_commit(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(calls.sync_comment_mentions, "sync_comment_mentions")
    order.attach_mock(session.commit, "commit")

    await _edit_comment(service, post)

    assert [c[0] for c in order.mock_calls] == [
        "render_markdown",
        "sync_comment_mentions",
        "commit",
    ]
    calls.sync_comment_mentions.assert_awaited_once_with(session, comment=comment)
    # the sync sees the new text
    assert comment.text == "new words"


async def test_edit_without_text_change_skips_sync(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment

    # tags only
    await _edit_comment(service, post, text="old words", tags="Frieren")
    # nothing changed
    await _edit_comment(service, post, text="old words", tags="Frieren")

    calls.sync_comment_mentions.assert_not_awaited()


async def test_edit_comment_text_in_grace(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=IN_GRACE)
    calls.get_comment.return_value = comment

    await _edit_comment(service, post)

    calls.add_comment_edit.assert_not_called()
    assert comment.edited_at is None
    assert comment.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_edit_comment_uses_configured_grace(
    session: MagicMock, calls: Calls, post: Post
) -> None:
    service = CommentService(
        cast(AsyncSession, session),
        Settings(database_url="", redis_url="", edit_grace_seconds=30),
    )
    comment = _own_comment(age=IN_GRACE)
    calls.get_comment.return_value = comment

    await _edit_comment(service, post)

    calls.add_comment_edit.assert_called_once_with(session, comment, at=comment.edited_at)
    assert comment.edited_at is not None


async def test_edit_comment_tags_only_after_grace(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    calls.get_comment.return_value = comment

    await _edit_comment(service, post, text="old words", tags="Frieren")

    calls.add_comment_edit.assert_called_once()
    assert comment.edited_at is None
    assert comment.tags == ["frieren"]
    assert comment.text_html == "<p>stored</p>"
    calls.render_markdown.assert_not_called()
    session.commit.assert_awaited_once_with()


async def test_edit_comment_normalized_same_is_noop(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE, text="hi")
    calls.get_comment.return_value = comment

    assert await _edit_comment(service, post, text="hi  \r\n", tags="Spoiler\nspoiler") is comment

    calls.add_comment_edit.assert_not_called()
    assert comment.edited_at is None
    session.commit.assert_not_awaited()


async def test_edit_comment_blank(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = _own_comment(age=AFTER_GRACE)

    with pytest.raises(CommentEditInvalid) as caught:
        await _edit_comment(service, post, text=" \n ", tags="Frieren")

    assert caught.value.slug == "k3x9qa"
    assert caught.value.errors == {"text": BLANK_TEXT}
    assert caught.value.values == {"text": "", "tags": "frieren"}
    session.commit.assert_not_awaited()


async def test_edit_comment_collects_errors(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = _own_comment(age=AFTER_GRACE)
    tags = "\n".join(f"tag {n}" for n in range(11))

    with pytest.raises(CommentEditInvalid) as caught:
        await _edit_comment(service, post, text="x" * (TEXT_MAX_LENGTH + 1), tags=tags)

    assert set(caught.value.errors) == {"text", "tags"}
    session.commit.assert_not_awaited()


async def test_edit_comment_unknown(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await _edit_comment(service, post)

    session.commit.assert_not_awaited()


async def test_edit_comment_not_author(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    comment.user_id = 8
    calls.get_comment.return_value = comment

    with pytest.raises(NotCommentAuthor):
        await _edit_comment(service, post)

    assert comment.text == "old words"
    session.commit.assert_not_awaited()


async def test_edit_comment_deleted(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    comment.deleted_at = DELETED_AT
    calls.get_comment.return_value = comment

    with pytest.raises(CommentNotFound) as caught:
        await _edit_comment(service, post)

    assert caught.value.slug == "K3X9QA"
    assert comment.text == "old words"
    session.commit.assert_not_awaited()


async def test_edit_comment_on_deleted_post(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.deleted_at = DELETED_AT
    comment = _own_comment(age=AFTER_GRACE)
    comment.parent_id = 10
    calls.get_comment.return_value = comment

    await _edit_comment(service, post)

    assert comment.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_thread_admin_loads_edits(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comments = [Comment(id=1, slug="k3x9qa", text="x", text_html="<p>a</p>")]
    calls.list_comments.return_value = comments
    post_edits = [PostEdit(id=1, post_id=3)]
    comment_edits = {1: [CommentEdit(id=2, comment_id=1)]}
    calls.list_post_edits.return_value = post_edits
    calls.list_comment_edits.return_value = comment_edits

    thread = await service.thread(post, ADMIN)

    calls.list_post_edits.assert_awaited_once_with(session, post)
    calls.list_comment_edits.assert_awaited_once_with(session, post)
    assert thread.post_edits is post_edits
    calls.build_tree.assert_called_once_with(comments, {1: "<p>a</p>"}, comment_edits)


async def test_thread_non_admin_skips_edits(
    service: CommentService, calls: Calls, post: Post
) -> None:
    thread = await service.thread(post, None)

    calls.list_post_edits.assert_not_awaited()
    calls.list_comment_edits.assert_not_awaited()
    assert thread.post_edits == []
    calls.build_tree.assert_called_once_with([], {}, {})


async def test_edit_comment_deleted_not_author(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = _own_comment(age=AFTER_GRACE)
    comment.user_id = 8
    comment.deleted_at = DELETED_AT
    calls.get_comment.return_value = comment

    # not found for everyone, not a refusal that confirms it exists
    with pytest.raises(CommentNotFound):
        await _edit_comment(service, post)

    session.commit.assert_not_awaited()


async def test_delete_comment_deleted_not_author(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=8, deleted_at=DELETED_AT)
    calls.get_comment.return_value = comment

    # not found, not a refusal that confirms it exists
    with pytest.raises(CommentNotFound) as caught:
        await service.delete_comment(actor=VIEWER, post=post, slug="K3X9QA")

    assert caught.value.slug == "K3X9QA"
    assert comment.deleted_at == DELETED_AT
    session.commit.assert_not_awaited()


async def test_comment_source(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", text="**hi**")

    assert await service.comment_source(post, "K3X9QA", None) == "**hi**"
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA")


@pytest.mark.parametrize(
    ("is_admin", "deleted", "text", "visible"),
    [
        (False, True, "body", False),
        (True, True, "body", True),
        # purged
        (True, True, None, False),
        (False, False, "body", True),
    ],
)
async def test_comment_source_hidden(
    service: CommentService,
    calls: Calls,
    post: Post,
    is_admin: bool,
    deleted: bool,
    text: str | None,
    visible: bool,
) -> None:
    calls.get_comment.return_value = Comment(
        id=11, slug="k3x9qa", text=text, deleted_at=DELETED_AT if deleted else None
    )
    viewer = ADMIN if is_admin else None

    if visible:
        assert await service.comment_source(post, "k3x9qa", viewer) == "body"
    else:
        with pytest.raises(CommentNotFound) as caught:
            await service.comment_source(post, "k3x9qa", viewer)
        assert caught.value.slug == "k3x9qa"


async def test_comment_source_unknown(service: CommentService, calls: Calls, post: Post) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.comment_source(post, "gone12", ADMIN)


async def test_comment_source_on_deleted_post(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.deleted_at = DELETED_AT
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", text="body")

    assert await service.comment_source(post, "k3x9qa", None) == "body"


REMOVED_AT = datetime(2026, 11, 18, tzinfo=UTC)


def _holder(*grants: Grant, user_id: int = 8) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    return user


def _removed_comment(comment_id: int = 1, **values: object) -> Comment:
    comment = Comment(
        id=comment_id,
        slug="r5t6yu",
        user_id=USER.id,
        text="x",
        text_html="<p>removed</p>",
        removed_at=REMOVED_AT,
        removed_by_id=9,
    )
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


async def test_thread_removed_comment_hidden_from_other(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [_removed_comment()]

    # the other remove grant doesn't show removed comments
    await service.thread(post, _holder(Grant.POST_REMOVE))

    calls.build_tree.assert_called_once_with(calls.list_comments.return_value, {1: None}, {})


async def test_thread_removed_comment_visible_to_author(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [_removed_comment()]

    await service.thread(post, _holder(user_id=USER.id))

    calls.build_tree.assert_called_once_with(
        calls.list_comments.return_value, {1: "<p>removed</p>"}, {}
    )


async def test_thread_removed_comment_visible_to_holder(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [_removed_comment()]

    await service.thread(post, _holder(Grant.COMMENT_REMOVE))

    calls.build_tree.assert_called_once_with(
        calls.list_comments.return_value, {1: "<p>removed</p>"}, {}
    )


async def test_thread_removed_post_hidden(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.user_id = USER.id
    post.text = "body"
    post.text_html = "<p>body</p>"
    post.removed_at = REMOVED_AT
    post.removed_by_id = 9
    calls.list_comments.return_value = [
        Comment(id=2, slug="m4y8rb", text="x", text_html="<p>b</p>")
    ]

    thread = await service.thread(post, _holder(Grant.COMMENT_REMOVE))

    assert thread.post_hidden
    assert thread.text_html is None
    # comments on a removed post are still shown
    calls.build_tree.assert_called_once_with(calls.list_comments.return_value, {2: "<p>b</p>"}, {})


async def test_thread_removed_post_visible_to_author(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.user_id = USER.id
    post.text_html = "<p>body</p>"
    post.removed_at = REMOVED_AT
    post.removed_by_id = 9

    thread = await service.thread(post, _holder(user_id=USER.id))

    assert not thread.post_hidden
    assert thread.text_html == "<p>body</p>"


async def test_thread_removed_and_deleted(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [_removed_comment(deleted_at=DELETED_AT)]

    await service.thread(post, _holder(Grant.COMMENT_REMOVE))
    await service.thread(post, ADMIN)

    assert [c.args[1] for c in calls.build_tree.call_args_list] == [
        {1: None},
        {1: "<p>removed</p>"},
    ]


async def test_thread_versions_admin_only(
    service: CommentService, calls: Calls, post: Post
) -> None:
    thread = await service.thread(post, _holder(Grant.ALL))

    calls.list_post_edits.assert_not_awaited()
    calls.list_comment_edits.assert_not_awaited()
    assert thread.post_edits == []


async def test_submit_reply_to_removed_refused(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = _removed_comment(user_id=8)

    with pytest.raises(CommentNotFound) as caught:
        await _submit(service, post, parent_slug="R5T6YU")

    assert caught.value.slug == "R5T6YU"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_reply_to_removed_by_author(
    service: CommentService, calls: Calls, post: Post
) -> None:
    parent = _removed_comment()
    calls.get_comment.return_value = parent

    await _submit(service, post, parent_slug="r5t6yu")

    assert calls.create_comment.await_args is not None
    assert calls.create_comment.await_args.kwargs["parent"] is parent


async def test_submit_reply_to_removed_by_holder(
    service: CommentService, calls: Calls, post: Post
) -> None:
    parent = _removed_comment(user_id=8)
    calls.get_comment.return_value = parent

    await service.submit(
        actor=_holder(Grant.COMMENT_REMOVE, user_id=5),
        post=post,
        parent_slug="r5t6yu",
        text="Hi",
        tags="",
    )

    assert calls.create_comment.await_args is not None
    assert calls.create_comment.await_args.kwargs["parent"] is parent


async def test_submit_reply_to_deleted_by_admin_refused(
    service: CommentService, calls: Calls, post: Post
) -> None:
    # an admin can see a deleted comment but still can't reply to it
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", text="x", deleted_at=DELETED_AT)

    with pytest.raises(CommentNotFound):
        await service.submit(actor=ADMIN, post=post, parent_slug="k3x9qa", text="Hi", tags="")

    calls.create_comment.assert_not_awaited()


@pytest.mark.parametrize("viewer", [None, _holder(Grant.POST_REMOVE)])
async def test_comment_source_removed_hidden(
    service: CommentService, calls: Calls, post: Post, viewer: Viewer | None
) -> None:
    calls.get_comment.return_value = _removed_comment()

    with pytest.raises(CommentNotFound):
        await service.comment_source(post, "r5t6yu", viewer)


@pytest.mark.parametrize("viewer", [_holder(user_id=USER.id), _holder(Grant.COMMENT_REMOVE)])
async def test_comment_source_removed_visible(
    service: CommentService, calls: Calls, post: Post, viewer: Viewer
) -> None:
    calls.get_comment.return_value = _removed_comment()

    assert await service.comment_source(post, "r5t6yu", viewer) == "x"


# locks


LOCKED_AT = datetime(2026, 11, 19, tzinfo=UTC)


def _locked_parent(**values: object) -> Comment:
    parent = Comment(id=11, slug="k3x9qa", user_id=8, text="parent", locked_at=LOCKED_AT)
    for name, value in values.items():
        setattr(parent, name, value)
    return parent


async def test_submit_post_locked(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.locked_at = LOCKED_AT

    # refused before the fields are checked
    with pytest.raises(CommentsLocked) as caught:
        await _submit(service, post, text="")

    assert caught.value.slug == "abc12"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_submit_reply_post_locked(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.locked_at = LOCKED_AT

    with pytest.raises(CommentsLocked):
        await _submit(service, post, parent_slug="K3X9QA")

    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "viewer", [_holder(Grant.POST_LOCK), _holder(Grant.ALL), ADMIN], ids=["holder", "all", "admin"]
)
async def test_submit_post_locked_holder(
    service: CommentService, session: MagicMock, calls: Calls, post: Post, viewer: Viewer
) -> None:
    post.locked_at = LOCKED_AT

    await service.submit(actor=viewer, post=post, parent_slug=None, text="Hi", tags="")

    calls.create_comment.assert_awaited_once()
    session.commit.assert_awaited_once()


async def test_submit_parent_locked(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = _locked_parent()

    with pytest.raises(CommentsLocked) as caught:
        await _submit(service, post, parent_slug="K3X9QA", text="")

    assert caught.value.slug == "k3x9qa"
    calls.create_comment.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("viewer", [_holder(Grant.COMMENT_LOCK), ADMIN], ids=["holder", "admin"])
async def test_submit_parent_locked_holder(
    service: CommentService, calls: Calls, post: Post, viewer: Viewer
) -> None:
    parent = _locked_parent()
    calls.get_comment.return_value = parent

    await service.submit(actor=viewer, post=post, parent_slug="k3x9qa", text="Hi", tags="")

    assert calls.create_comment.await_args is not None
    assert calls.create_comment.await_args.kwargs["parent"] is parent


async def test_submit_child_of_locked_allowed(
    service: CommentService, calls: Calls, post: Post
) -> None:
    # the lock blocks replies to the locked comment only, not to comments under it
    child = Comment(id=12, slug="c4ild9", parent_id=11, user_id=8, text="child")
    calls.get_comment.return_value = child

    await _submit(service, post, parent_slug="c4ild9")

    assert calls.create_comment.await_args is not None
    assert calls.create_comment.await_args.kwargs["parent"] is child


@pytest.mark.parametrize("grant", [Grant.POST_LOCK, Grant.COMMENT_LOCK])
async def test_submit_both_locks_need_both_grants(
    service: CommentService, calls: Calls, post: Post, grant: Grant
) -> None:
    post.locked_at = LOCKED_AT
    calls.get_comment.return_value = _locked_parent()

    with pytest.raises(CommentsLocked):
        await service.submit(
            actor=_holder(grant, user_id=5), post=post, parent_slug="k3x9qa", text="Hi", tags=""
        )

    calls.create_comment.assert_not_awaited()


async def test_submit_both_locks_with_both_grants(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.locked_at = LOCKED_AT
    calls.get_comment.return_value = _locked_parent()

    await service.submit(
        actor=_holder(Grant.POST_LOCK, Grant.COMMENT_LOCK, user_id=5),
        post=post,
        parent_slug="k3x9qa",
        text="Hi",
        tags="",
    )

    calls.create_comment.assert_awaited_once()


async def test_submit_reply_to_removed_before_lock(
    service: CommentService, calls: Calls, post: Post
) -> None:
    # a removed parent the user can't see is not found, before any lock is checked
    post.locked_at = LOCKED_AT
    calls.get_comment.return_value = _removed_comment(user_id=8, locked_at=LOCKED_AT)

    with pytest.raises(CommentNotFound):
        await _submit(service, post, parent_slug="r5t6yu")


async def test_edit_comment_in_locked_post(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.locked_at = LOCKED_AT
    comment = _own_comment(age=AFTER_GRACE)
    comment.locked_at = LOCKED_AT
    calls.get_comment.return_value = comment

    await _edit_comment(service, post)

    assert comment.text == "new words"
    session.commit.assert_awaited_once_with()


async def test_delete_comment_in_locked_post(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    post.locked_at = LOCKED_AT
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id, locked_at=LOCKED_AT)
    calls.get_comment.return_value = comment

    await service.delete_comment(actor=VIEWER, post=post, slug="k3x9qa")

    assert comment.deleted_at is not None
    session.commit.assert_awaited_once_with()
