"""
Submitting, deleting and editing comments, and reading a post's thread: the operations the
comment routes perform.

`submit`, `delete_comment` and `edit_comment` commit their own work; the comment primitives
they call don't.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.config import Settings
from endless_moe.data.comments import (
    CommentNotFound,
    add_comment_edit,
    create_comment,
    get_comment,
    list_comment_edits,
    list_comments,
)
from endless_moe.data.groups import list_group_paths
from endless_moe.data.posts import list_post_edits, normalize_text
from endless_moe.errors import NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.comment import Comment
from endless_moe.models.comment_edit import CommentEdit
from endless_moe.models.post import Post, validate_text
from endless_moe.models.post_edit import PostEdit
from endless_moe.models.tags import validate_tags
from endless_moe.models.user import User
from endless_moe.services.comment_tree import TreeToken, build_tree, flatten_tree, prune_hidden
from endless_moe.services.tags import normalize_tags

BLANK_TEXT = "Comments can't be blank."


class CommentInvalid(Exception):
    """
    Comment refused; `errors` maps form field names to messages.

    `values` holds every field as normalized, for re-rendering the form. `parent_slug` is the
    stored slug of the comment being replied to, `None` for a top-level comment.
    """

    def __init__(
        self, parent_slug: str | None, values: dict[str, str], errors: dict[str, str]
    ) -> None:
        super().__init__(f"comment invalid: {', '.join(errors)}")
        self.parent_slug = parent_slug
        self.values = values
        self.errors = errors


class CommentEditInvalid(Exception):
    """
    Edit refused; `errors` maps form field names to messages.

    `values` holds every field as normalized, for re-rendering the form. `slug` is the stored
    slug of the comment being edited.
    """

    def __init__(self, slug: str, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"comment edit invalid: {', '.join(errors)}")
        self.slug = slug
        self.values = values
        self.errors = errors


class NotCommentAuthor(NotAllowed):
    def __init__(self, slug: str) -> None:
        super().__init__(f"not the author of comment {slug}")
        self.slug = slug


class CommentsClosed(NotAllowed):
    """The post is deleted."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"comments closed on {slug}")
        self.slug = slug


@dataclass(frozen=True)
class Thread:
    # the post's text as HTML; None when the post has no text or is hidden from the viewer
    text_html: str | None
    tokens: list[TreeToken]
    # comments on the post that aren't deleted
    count: int
    # the post is deleted and the viewer may not see its content
    post_hidden: bool = False
    # the post's saved earlier versions, newest first; only filled in for admins
    post_edits: list[PostEdit] = field(default_factory=list)


class CommentService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def submit(
        self, *, user: User, post: Post, parent_slug: str | None, text: str, tags: str
    ) -> Comment:
        """
        Create and commit a comment, raising `CommentInvalid` with every field error.

        Raises `CommentNotFound` without checking the fields when `parent_slug` isn't the slug
        of a live comment on `post`, then `CommentsClosed` when `post` is deleted.
        """
        parent = None
        if parent_slug is not None:
            parent = await get_comment(self.session, post, parent_slug)
            # a deleted parent can't be replied to, the same as one that never existed
            if parent is None or parent.deleted_at is not None:
                raise CommentNotFound(parent_slug)
        if post.deleted_at is not None:
            raise CommentsClosed(post.slug)

        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        errors = {}
        if normalized_text is None:
            errors["text"] = BLANK_TEXT
        else:
            try:
                validate_text(normalized_text)
            except ValueError as error:
                errors["text"] = str(error)
        try:
            validate_tags(tag_list)
        except ValueError as error:
            errors["tags"] = str(error)
        if normalized_text is None or errors:
            values = {"text": normalized_text or "", "tags": "\n".join(tag_list)}
            raise CommentInvalid(None if parent is None else parent.slug, values, errors)

        comment = await create_comment(
            self.session, post=post, user=user, parent=parent, text=normalized_text, tags=tag_list
        )
        # needs the slug create_comment assigns; flushed as an UPDATE by the commit
        comment.text_html = render_markdown(
            comment.text or "", comment.markdown_id_prefix, await list_group_paths(self.session)
        )
        await self.session.commit()
        return comment

    async def delete_comment(self, *, user: User, post: Post, slug: str) -> Comment:
        """
        Mark the comment on `post` with `slug` deleted by its author, commit, and return it.

        Deleting a deleted comment changes nothing for its author. Raises `CommentNotFound` for
        an unknown `slug`, or a deleted comment `user` didn't write; `NotCommentAuthor` when
        `user` didn't write a live one.
        """
        comment = await get_comment(self.session, post, slug)
        # to anyone but its author, a deleted comment is the same as one that never existed
        if comment is None or (comment.deleted_at is not None and comment.user_id != user.id):
            raise CommentNotFound(slug)
        if comment.user_id != user.id:
            raise NotCommentAuthor(comment.slug)
        if comment.deleted_at is None:
            comment.deleted_at = datetime.now(UTC)
            await self.session.commit()
        return comment

    async def edit_comment(
        self, *, user: User, post: Post, slug: str, text: str, tags: str
    ) -> Comment:
        """
        Change the text and tags of the comment on `post` with `slug` by its author, commit, and
        return it with its author set.

        Raises `CommentNotFound` for an unknown or deleted comment, `NotCommentAuthor` when
        `user` didn't write it, and `CommentEditInvalid` with every field error. A deleted post
        or parent doesn't block it. Changing nothing commits nothing. After the edit grace
        period, an edit first saves the earlier text and tags, and a text change sets
        `edited_at`. The row stays locked until the commit, so a concurrent delete waits
        for it.
        """
        comment = await get_comment(self.session, post, slug, lock=True)
        # a deleted comment can't be edited, the same as one that never existed
        if comment is None or comment.deleted_at is not None:
            raise CommentNotFound(slug)
        if comment.user_id != user.id:
            raise NotCommentAuthor(comment.slug)
        set_committed_value(comment, "user", user)
        now = datetime.now(UTC)

        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        errors = {}
        if normalized_text is None:
            errors["text"] = BLANK_TEXT
        else:
            try:
                validate_text(normalized_text)
            except ValueError as error:
                errors["text"] = str(error)
        try:
            validate_tags(tag_list)
        except ValueError as error:
            errors["tags"] = str(error)
        if normalized_text is None or errors:
            values = {"text": normalized_text or "", "tags": "\n".join(tag_list)}
            raise CommentEditInvalid(comment.slug, values, errors)

        text_changed = normalized_text != comment.text
        if not text_changed and tag_list == comment.tags:
            return comment
        if not comment.in_edit_grace(now, self.settings.edit_grace):
            add_comment_edit(self.session, comment, at=now)
            if text_changed:
                comment.edited_at = now
        comment.tags = tag_list
        if text_changed:
            comment.text = normalized_text
            comment.text_html = render_markdown(
                normalized_text, comment.markdown_id_prefix, await list_group_paths(self.session)
            )
        await self.session.commit()
        return comment

    async def comment_source(self, post: Post, slug: str, *, viewer_is_admin: bool) -> str:
        """
        Return the Markdown source of the comment on `post` with `slug`, as `viewer_is_admin` may
        see it.

        Raises `CommentNotFound` for an unknown comment or one the viewer can't see in the tree:
        deleted, unless an admin views it before the purge. A deleted post doesn't hide its
        comments.
        """
        comment = await get_comment(self.session, post, slug)
        # purged content is NULL, so admins see only what the purge hasn't erased
        if (
            comment is None
            or comment.text is None
            or (comment.deleted_at is not None and not viewer_is_admin)
        ):
            raise CommentNotFound(slug)
        return comment.text

    async def thread(self, post: Post, *, viewer_is_admin: bool) -> Thread:
        """
        Return `post`'s rendered text and its comment tree, as `viewer_is_admin` may see them.

        Deleted content is visible only to admins, and only until the purge erases it. Hidden
        content has `None` for its HTML; a hidden comment with no visible reply below it is
        pruned from the tree. Stored HTML is used where present; the rest is rendered now and
        not saved. Group paths load once, and only when something visible renders now.
        Saved earlier versions of the post and its comments load for admins only.
        """
        comments = await list_comments(self.session, post)
        # purged content is NULL, so admins see only what the purge hasn't erased
        post_visible = post.deleted_at is None or (viewer_is_admin and post.title is not None)
        visible = {
            c.id
            for c in comments
            if c.deleted_at is None or (viewer_is_admin and c.text is not None)
        }
        # the post's text when it is visible and has no stored HTML
        post_text = post.text if post_visible and post.text_html is None else None
        group_paths: set[str] = set()
        if post_text is not None or any(c.id in visible and c.text_html is None for c in comments):
            group_paths = await list_group_paths(self.session)

        text_html = post.text_html if post_visible else None
        if post_text is not None:
            text_html = render_markdown(post_text, post.markdown_id_prefix, group_paths)
        comments_html: dict[int, str | None] = {
            c.id: (
                c.text_html
                if c.text_html is not None
                else render_markdown(c.text or "", c.markdown_id_prefix, group_paths)
            )
            if c.id in visible
            else None
            for c in comments
        }
        post_edits: list[PostEdit] = []
        comment_edits: dict[int, list[CommentEdit]] = {}
        if viewer_is_admin:
            post_edits = await list_post_edits(self.session, post)
            comment_edits = await list_comment_edits(self.session, post)
        tokens = flatten_tree(prune_hidden(build_tree(comments, comments_html, comment_edits)))
        count = sum(c.deleted_at is None for c in comments)
        return Thread(text_html, tokens, count, post_hidden=not post_visible, post_edits=post_edits)
