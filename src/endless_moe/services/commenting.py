"""
Submitting comments and reading a post's thread: the operations the comment routes perform.

`submit` commits its own work; the comment primitives it calls don't.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.errors import NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post, validate_text
from endless_moe.models.tags import validate_tags
from endless_moe.models.user import User
from endless_moe.services.comment_tree import TreeToken, build_tree, flatten_tree, prune_hidden
from endless_moe.services.comments import (
    CommentNotFound,
    create_comment,
    get_comment,
    list_comments,
)
from endless_moe.services.groups import list_group_paths
from endless_moe.services.posts import normalize_text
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


class NotCommentAuthor(NotAllowed):
    def __init__(self, slug: str) -> None:
        super().__init__(f"not the author of comment {slug}")
        self.slug = slug


class CommentsClosed(NotAllowed):
    """The post, or the comment being replied to, is deleted."""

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


class CommentingService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def submit(
        self, *, user: User, post: Post, parent_slug: str | None, text: str, tags: str
    ) -> Comment:
        """
        Create and commit a comment, raising `CommentInvalid` with every field error.

        Raises `CommentNotFound` without checking the fields when `parent_slug` isn't the slug
        of a comment on `post`, then `CommentsClosed` when `post` or the parent is deleted.
        """
        parent = None
        if parent_slug is not None:
            parent = await get_comment(self.session, post, parent_slug)
            if parent is None:
                raise CommentNotFound(parent_slug)
        if post.deleted_at is not None:
            raise CommentsClosed(post.slug)
        if parent is not None and parent.deleted_at is not None:
            raise CommentsClosed(parent.slug)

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

        Deleting a deleted comment changes nothing. Raises `CommentNotFound` for an unknown
        `slug`, `NotCommentAuthor` when `user` didn't write it.
        """
        comment = await get_comment(self.session, post, slug)
        if comment is None:
            raise CommentNotFound(slug)
        if comment.user_id != user.id:
            raise NotCommentAuthor(comment.slug)
        if comment.deleted_at is None:
            comment.deleted_at = datetime.now(UTC)
            await self.session.commit()
        return comment

    async def thread(self, post: Post, *, viewer_is_admin: bool) -> Thread:
        """
        Return `post`'s rendered text and its comment tree, as `viewer_is_admin` may see them.

        Deleted content is visible only to admins, and only until the purge erases it. Hidden
        content has `None` for its HTML; a hidden comment with no visible reply below it is
        pruned from the tree. Stored HTML is used where present; the rest is rendered now and
        not saved. Group paths load once, and only when something visible renders now.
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
        tokens = flatten_tree(prune_hidden(build_tree(comments, comments_html)))
        count = sum(c.deleted_at is None for c in comments)
        return Thread(text_html, tokens, count, post_hidden=not post_visible)
