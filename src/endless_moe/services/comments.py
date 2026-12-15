"""
Submitting, deleting and editing comments, and reading a post's thread: the operations the
comment routes perform.

`submit`, `delete_comment` and `edit_comment` commit their own work; the comment primitives
they call don't.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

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
from endless_moe.data.posts import list_post_edits, normalize_text, refresh_post_activity
from endless_moe.data.reports import close_open_reports
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.comment import Comment
from endless_moe.models.comment_edit import CommentEdit
from endless_moe.models.post import Post, validate_text
from endless_moe.models.post_edit import PostEdit
from endless_moe.models.report import ReportOutcome
from endless_moe.models.tags import validate_tags
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.comment_tree import (
    TreeToken,
    build_tree,
    flatten_tree,
    prune_hidden,
    visit_marks,
)
from endless_moe.services.notifications import notify_comment, sync_comment_mentions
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


class CommentsLocked(NotAllowed):
    """The post, or the comment being replied to, is locked, and the user may not lock it."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"comments locked on {slug}")
        self.slug = slug


@dataclass(frozen=True)
class Thread:
    # the post's text as HTML; None when the post has no text or is hidden from the viewer
    text_html: str | None
    tokens: list[TreeToken]
    # comments on the post that aren't deleted or removed
    count: int
    # the post is deleted or removed and the viewer may not see its content
    post_hidden: bool = False
    # the post's saved earlier versions, newest first; only filled in for admins
    post_edits: list[PostEdit] = field(default_factory=list)
    # comments new since the viewer's last visit
    new_count: int = 0


class CommentService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def submit(
        self, *, actor: Viewer, post: Post, parent_slug: str | None, text: str, tags: str
    ) -> Comment:
        """
        Create and commit a comment, raising `CommentInvalid` with every field error.

        Raises `Banned` for a banned user; then `CommentNotFound` without checking the fields
        when `parent_slug` isn't the slug
        of a comment on `post` that is live, or removed and visible to `actor`; then
        `CommentsClosed` when `post` is deleted; then `CommentsLocked` when `post` is locked
        and `actor` may not lock posts, or the parent is locked and `actor` may not lock
        comments.
        """
        if actor.banned:
            raise Banned
        parent = None
        if parent_slug is not None:
            parent = await get_comment(self.session, post, parent_slug, with_users=True)
            # a deleted parent, or a removed one `actor` can't see, can't be replied to, the
            # same as one that never existed
            if parent is None or parent.deleted_at is not None or not parent.visible_to(actor):
                raise CommentNotFound(parent_slug)
        if post.deleted_at is not None:
            raise CommentsClosed(post.slug)
        if post.locked_at is not None and not actor.may(Grant.POST_LOCK):
            raise CommentsLocked(post.slug)
        if (
            parent is not None
            and parent.locked_at is not None
            and not actor.may(Grant.COMMENT_LOCK)
        ):
            raise CommentsLocked(parent.slug)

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
            self.session,
            post=post,
            user_id=actor.id,
            parent=parent,
            text=normalized_text,
            tags=tag_list,
        )
        # needs the slug create_comment assigns; flushed as an UPDATE by the commit
        comment.text_html = render_markdown(
            comment.text or "", comment.markdown_id_prefix, await list_group_paths(self.session)
        )
        await refresh_post_activity(self.session, {post.id})
        await notify_comment(self.session, comment=comment, post=post, parent=parent)
        await self.session.commit()
        return comment

    async def delete_comment(self, *, actor: Viewer, post: Post, slug: str) -> Comment:
        """
        Mark the comment on `post` with `slug` deleted by its author, commit, and return it.

        Deleting a deleted comment changes nothing for its author. Raises `CommentNotFound` for
        an unknown `slug`, or a deleted comment `actor` didn't write; `NotCommentAuthor` when
        `actor` didn't write a live one. Deleting closes the comment's open reports as `deleted`,
        with no closer. The row stays locked until the commit, so a concurrent report waits and
        then sees the comment deleted.
        """
        comment = await get_comment(self.session, post, slug, lock=True)
        # to anyone but its author, a deleted comment is the same as one that never existed
        if comment is None or (comment.deleted_at is not None and comment.user_id != actor.id):
            raise CommentNotFound(slug)
        if comment.user_id != actor.id:
            raise NotCommentAuthor(comment.slug)
        if comment.deleted_at is None:
            now = datetime.now(UTC)
            comment.deleted_at = now
            await close_open_reports(
                self.session,
                comment_id=comment.id,
                outcome=ReportOutcome.DELETED,
                closed_by_id=None,
                at=now,
            )
            await refresh_post_activity(self.session, {post.id})
            await self.session.commit()
        return comment

    async def edit_comment(
        self, *, actor: Viewer, post: Post, slug: str, text: str, tags: str
    ) -> Comment:
        """
        Change the text and tags of the comment on `post` with `slug` by its author, commit, and
        return it with its author and remover loaded.

        Raises `CommentNotFound` for an unknown or deleted comment, `NotCommentAuthor` when
        `actor` didn't write it, and `CommentEditInvalid` with every field error. A deleted post
        or parent doesn't block it. Changing nothing commits nothing. After the edit grace
        period, an edit first saves the earlier text and tags, and a text change sets
        `edited_at`. The row stays locked until the commit, so a concurrent delete waits
        for it.
        """
        comment = await get_comment(self.session, post, slug, lock=True, with_users=True)
        # a deleted comment can't be edited, the same as one that never existed
        if comment is None or comment.deleted_at is not None:
            raise CommentNotFound(slug)
        if comment.user_id != actor.id:
            raise NotCommentAuthor(comment.slug)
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
            await sync_comment_mentions(self.session, comment=comment)
        await self.session.commit()
        return comment

    async def comment_source(self, post: Post, slug: str, viewer: Viewer | None) -> str:
        """
        Return the Markdown source of the comment on `post` with `slug`, as `viewer` may see it.

        Raises `CommentNotFound` for an unknown comment or one `viewer` can't see
        (`Comment.visible_to`). A deleted or removed post doesn't hide its comments.
        """
        comment = await get_comment(self.session, post, slug)
        if comment is None or comment.text is None or not comment.visible_to(viewer):
            raise CommentNotFound(slug)
        return comment.text

    async def thread(
        self, post: Post, viewer: Viewer | None, last_visit: datetime | None = None
    ) -> Thread:
        """
        Return `post`'s rendered text and its comment tree, as `viewer` may see them.

        What `viewer` sees follows `Post.visible_to` and `Comment.visible_to`. Hidden
        content has `None` for its HTML; a hidden comment with no visible reply below it is
        pruned from the tree, unless it is admin-deleted and `viewer` wrote it or holds
        `Grant.COMMENT_REMOVE`, who see its "Deleted by an admin" notice. Stored HTML is
        used where present; the rest is rendered now and not saved. Group paths load once,
        and only when something visible renders now. Saved earlier versions of the post and
        its comments load for admins only. With `viewer` and `last_visit`, comments new
        since `last_visit` are marked, and old branches collapsed per the viewer's
        preference, as `visit_marks` decides.
        """
        comments = await list_comments(self.session, post)
        post_visible = post.visible_to(viewer)
        visible = {c.id for c in comments if c.visible_to(viewer)}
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
        if viewer is not None and viewer.is_admin:
            post_edits = await list_post_edits(self.session, post)
            comment_edits = await list_comment_edits(self.session, post)
        noticed = {
            c.id
            for c in comments
            if c.admin_deleted
            and viewer is not None
            and (viewer.id == c.user_id or viewer.may(Grant.COMMENT_REMOVE))
        }
        roots = prune_hidden(build_tree(comments, comments_html, comment_edits), noticed)
        new: set[int] = set()
        collapsed: set[int] = set()
        if viewer is not None and last_visit is not None:
            new, collapsed = visit_marks(
                roots,
                since=last_visit,
                viewer_id=viewer.id,
                collapse=viewer.preferences.collapse_old_comments,
            )
        tokens = flatten_tree(roots, new=new, collapsed=collapsed)
        count = sum(c.deleted_at is None and c.removed_at is None for c in comments)
        return Thread(
            text_html,
            tokens,
            count,
            post_hidden=not post_visible,
            post_edits=post_edits,
            new_count=len(new),
        )

    async def comment_html(self, comment: Comment, viewer: Viewer) -> str | None:
        """
        Return `comment`'s HTML as `viewer` may see it, `None` when hidden from them.

        Stored HTML is used where present; otherwise the text is rendered now and not saved,
        as in `thread`.
        """
        if not comment.visible_to(viewer):
            return None
        if comment.text_html is not None:
            return comment.text_html
        return render_markdown(
            comment.text or "", comment.markdown_id_prefix, await list_group_paths(self.session)
        )
