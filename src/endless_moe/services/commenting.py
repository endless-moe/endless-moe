"""
Submitting comments and reading a post's thread: the operations the comment routes perform.

`submit` commits its own work; the comment primitives it calls don't.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.lib.markdown import render_markdown
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post, validate_text
from endless_moe.models.tags import validate_tags
from endless_moe.models.user import User
from endless_moe.services.comment_tree import TreeToken, build_tree, flatten_tree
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


@dataclass(frozen=True)
class Thread:
    # the post's text as HTML; None when the post has no text
    text_html: str | None
    tokens: list[TreeToken]
    # comments on the post
    count: int


class CommentingService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def submit(
        self, *, user: User, post: Post, parent_slug: str | None, text: str, tags: str
    ) -> Comment:
        """
        Create and commit a comment, raising `CommentInvalid` with every field error.

        Raises `CommentNotFound` without checking the fields when `parent_slug` isn't the slug
        of a comment on `post`.
        """
        parent = None
        if parent_slug is not None:
            parent = await get_comment(self.session, post, parent_slug)
            if parent is None:
                raise CommentNotFound(parent_slug)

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
            comment.text, comment.markdown_id_prefix, await list_group_paths(self.session)
        )
        await self.session.commit()
        return comment

    async def thread(self, post: Post) -> Thread:
        """
        Return `post`'s rendered text and its comment tree.

        Stored HTML is used where present; the rest is rendered now and not saved. Group paths
        load once, and only when something renders now.
        """
        comments = await list_comments(self.session, post)
        # the post's text when it has no stored HTML
        post_text = post.text if post.text_html is None else None
        group_paths: set[str] = set()
        if post_text is not None or any(c.text_html is None for c in comments):
            group_paths = await list_group_paths(self.session)

        text_html = post.text_html
        if post_text is not None:
            text_html = render_markdown(post_text, post.markdown_id_prefix, group_paths)
        comments_html = {
            c.id: c.text_html
            if c.text_html is not None
            else render_markdown(c.text, c.markdown_id_prefix, group_paths)
            for c in comments
        }
        tokens = flatten_tree(build_tree(comments, comments_html))
        return Thread(text_html, tokens, len(comments))
