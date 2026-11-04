from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.models import Comment, CommentEdit, Post, PostEdit, User
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.services import comments as comment_service_module
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import (
    BLANK_TEXT,
    CommentEditInvalid,
    CommentInvalid,
    CommentsClosed,
    CommentService,
    NotCommentAuthor,
    Thread,
)

USER = User(id=7, username="MyUser")
PARENT = Comment(id=11, slug="k3x9qa")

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
    return await service.submit(user=USER, post=post, parent_slug=parent_slug, text=text, tags=tags)


async def test_submit_top_level(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    order = MagicMock()
    order.attach_mock(calls.render_markdown, "render_markdown")
    order.attach_mock(session.commit, "commit")

    comment = await _submit(service, post, text="one\r\ntwo\r\n", tags="Spoilers\r\nFrieren")

    assert comment is calls.create_comment.return_value
    calls.get_comment.assert_not_awaited()
    calls.create_comment.assert_awaited_once_with(
        session,
        post=post,
        user=USER,
        parent=None,
        text="one\ntwo",
        tags=["spoilers", "frieren"],
    )
    calls.list_group_paths.assert_awaited_once_with(session)
    # the comment's text, as create_comment returned it, under the comment's id prefix
    assert order.mock_calls == [
        call.render_markdown("Hi", "comment-m4y8rb", {"anime"}),
        call.commit(),
    ]
    assert comment.text_html == "<p>html</p>"


async def test_submit_reply(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    await _submit(service, post, parent_slug="K3X9QA")

    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA")
    assert calls.create_comment.await_args is not None
    assert calls.create_comment.await_args.kwargs["parent"] is PARENT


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
    calls.list_comments.return_value = [Comment(id=1, slug="k3x9qa", text_html="<p>stored</p>")]

    thread = await service.thread(post, viewer_is_admin=False)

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

    thread = await service.thread(post, viewer_is_admin=False)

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
    thread = await service.thread(post, viewer_is_admin=False)

    assert thread.text_html is None
    calls.list_group_paths.assert_not_awaited()


async def test_thread_tokens_and_count(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text_html="<p>a</p>"),
        Comment(id=2, slug="m4y8rb", text_html="<p>b</p>"),
    ]
    roots = [CommentNode(comments[0], "<p>a</p>")]
    tokens = [TreeToken("comment_start", roots[0]), TreeToken("comment_end")]
    calls.list_comments.return_value = comments
    pruned = [CommentNode(comments[1], "<p>b</p>")]
    calls.build_tree.return_value = roots
    calls.prune_hidden.return_value = pruned
    calls.flatten_tree.return_value = tokens

    thread = await service.thread(post, viewer_is_admin=False)

    calls.list_comments.assert_awaited_once_with(session, post)
    calls.prune_hidden.assert_called_once_with(roots)
    calls.flatten_tree.assert_called_once_with(pruned)
    assert thread == Thread(None, tokens, 2)


DELETED_AT = datetime(2026, 10, 20, tzinfo=UTC)


async def test_delete_comment(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id)
    calls.get_comment.return_value = comment

    assert await service.delete_comment(user=USER, post=post, slug="K3X9QA") is comment

    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA")
    assert comment.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_comment_unknown(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.delete_comment(user=USER, post=post, slug="gone12")

    session.commit.assert_not_awaited()


async def test_delete_comment_not_author(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=8)
    calls.get_comment.return_value = comment

    with pytest.raises(NotCommentAuthor):
        await service.delete_comment(user=USER, post=post, slug="k3x9qa")

    assert comment.deleted_at is None
    session.commit.assert_not_awaited()


async def test_delete_comment_already_deleted_is_noop(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    comment = Comment(id=11, slug="k3x9qa", user_id=USER.id, deleted_at=DELETED_AT)
    calls.get_comment.return_value = comment

    assert await service.delete_comment(user=USER, post=post, slug="k3x9qa") is comment

    assert comment.deleted_at == DELETED_AT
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

    await service.thread(post, viewer_is_admin=False)

    # None is the placeholder; prune_hidden keeps it, as it has a visible reply
    calls.build_tree.assert_called_once_with(comments, {1: None, 2: "<p>reply</p>"}, {})
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value)


async def test_thread_prunes_fully_deleted_branch(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text="gone", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", parent_id=1, text="also gone", deleted_at=DELETED_AT),
    ]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, viewer_is_admin=False)

    calls.build_tree.assert_called_once_with(comments, {1: None, 2: None}, {})
    calls.prune_hidden.assert_called_once_with(calls.build_tree.return_value)
    calls.flatten_tree.assert_called_once_with(calls.prune_hidden.return_value)
    # nothing visible is rendered, so group paths aren't looked up either
    calls.render_markdown.assert_not_called()
    calls.list_group_paths.assert_not_awaited()
    assert thread.count == 0


async def test_thread_admin_sees_deleted_branch(
    service: CommentService, calls: Calls, post: Post
) -> None:
    comments = [
        Comment(id=1, slug="k3x9qa", text="gone", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", parent_id=1, text="also gone", deleted_at=DELETED_AT),
    ]
    calls.list_comments.return_value = comments

    thread = await service.thread(post, viewer_is_admin=True)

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

    await service.thread(post, viewer_is_admin=True)

    calls.build_tree.assert_called_once_with(comments, {1: None, 2: "<p>reply</p>"}, {})
    calls.render_markdown.assert_not_called()


async def test_thread_deleted_post_hidden(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.text = "secret text"
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, viewer_is_admin=False)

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

    thread = await service.thread(post, viewer_is_admin=False)

    assert thread.text_html is None


async def test_thread_deleted_post_admin(service: CommentService, calls: Calls, post: Post) -> None:
    post.text = "secret text"
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, viewer_is_admin=True)

    assert not thread.post_hidden
    assert thread.text_html == "<p>html</p>"
    calls.render_markdown.assert_called_once_with("secret text", "post-abc12", {"anime"})


async def test_thread_purged_post_admin(service: CommentService, calls: Calls, post: Post) -> None:
    post.title = None
    post.deleted_at = DELETED_AT

    thread = await service.thread(post, viewer_is_admin=True)

    assert thread.post_hidden
    assert thread.text_html is None


async def test_thread_count_excludes_deleted(
    service: CommentService, calls: Calls, post: Post
) -> None:
    calls.list_comments.return_value = [
        Comment(id=1, slug="k3x9qa", text_html="<p>a</p>", deleted_at=DELETED_AT),
        Comment(id=2, slug="m4y8rb", text_html="<p>b</p>"),
        Comment(id=3, slug="p7q2wd", text_html="<p>c</p>"),
    ]

    for viewer_is_admin in (False, True):
        thread = await service.thread(post, viewer_is_admin=viewer_is_admin)
        assert thread.count == 2


def _own_comment(
    *, age: timedelta, text: str = "old words", tags: list[str] | None = None
) -> Comment:
    return Comment(
        id=11,
        slug="k3x9qa",
        user_id=USER.id,
        text=text,
        text_html="<p>stored</p>",
        tags=tags if tags is not None else ["spoilers"],
        created_at=datetime.now(UTC) - age,
    )


AFTER_GRACE = timedelta(hours=1)
IN_GRACE = timedelta(minutes=1)


async def _edit_comment(
    service: CommentService, post: Post, *, text: str = "new words", tags: str = "spoilers"
) -> Comment:
    return await service.edit_comment(user=USER, post=post, slug="K3X9QA", text=text, tags=tags)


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

    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", lock=True)
    # set for rendering; get_comment doesn't load it
    assert comment.user is USER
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

    assert await _edit_comment(service, post, text="hi  \r\n", tags="Spoilers\nspoilers") is comment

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
    comments = [Comment(id=1, slug="k3x9qa", text_html="<p>a</p>")]
    calls.list_comments.return_value = comments
    post_edits = [PostEdit(id=1, post_id=3)]
    comment_edits = {1: [CommentEdit(id=2, comment_id=1)]}
    calls.list_post_edits.return_value = post_edits
    calls.list_comment_edits.return_value = comment_edits

    thread = await service.thread(post, viewer_is_admin=True)

    calls.list_post_edits.assert_awaited_once_with(session, post)
    calls.list_comment_edits.assert_awaited_once_with(session, post)
    assert thread.post_edits is post_edits
    calls.build_tree.assert_called_once_with(comments, {1: "<p>a</p>"}, comment_edits)


async def test_thread_non_admin_skips_edits(
    service: CommentService, calls: Calls, post: Post
) -> None:
    thread = await service.thread(post, viewer_is_admin=False)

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
        await service.delete_comment(user=USER, post=post, slug="K3X9QA")

    assert caught.value.slug == "K3X9QA"
    assert comment.deleted_at == DELETED_AT
    session.commit.assert_not_awaited()


async def test_comment_source(
    service: CommentService, session: MagicMock, calls: Calls, post: Post
) -> None:
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", text="**hi**")

    assert await service.comment_source(post, "K3X9QA", viewer_is_admin=False) == "**hi**"
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA")


@pytest.mark.parametrize(
    ("viewer_is_admin", "deleted", "text", "visible"),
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
    viewer_is_admin: bool,
    deleted: bool,
    text: str | None,
    visible: bool,
) -> None:
    calls.get_comment.return_value = Comment(
        id=11, slug="k3x9qa", text=text, deleted_at=DELETED_AT if deleted else None
    )

    if visible:
        assert await service.comment_source(post, "k3x9qa", viewer_is_admin=viewer_is_admin) == (
            "body"
        )
    else:
        with pytest.raises(CommentNotFound) as caught:
            await service.comment_source(post, "k3x9qa", viewer_is_admin=viewer_is_admin)
        assert caught.value.slug == "k3x9qa"


async def test_comment_source_unknown(service: CommentService, calls: Calls, post: Post) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.comment_source(post, "gone12", viewer_is_admin=True)


async def test_comment_source_on_deleted_post(
    service: CommentService, calls: Calls, post: Post
) -> None:
    post.deleted_at = DELETED_AT
    calls.get_comment.return_value = Comment(id=11, slug="k3x9qa", text="body")

    assert await service.comment_source(post, "k3x9qa", viewer_is_admin=False) == "body"
