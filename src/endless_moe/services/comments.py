"""Comments and the comment thread of a post."""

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
from endless_moe.services.tags import added_comment_tags_error, normalize_tags

BLANK_TEXT = "Comments can't be blank."


class CommentInvalid(Exception):
    """
    `errors` maps form fields to messages. `values` refills the form.

    `parent_slug` is None for a top-level comment.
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
    `errors` maps form fields to messages. `values` refills the form.

    `saved_tags` are the comment's tags from before the edit.
    """

    def __init__(
        self, slug: str, saved_tags: list[str], values: dict[str, str], errors: dict[str, str]
    ) -> None:
        super().__init__(f"comment edit invalid: {', '.join(errors)}")
        self.slug = slug
        self.saved_tags = saved_tags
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
    """The post or the parent comment is locked and the user isn't allowed to lock it."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"comments locked on {slug}")
        self.slug = slug


@dataclass(frozen=True)
class Thread:
    # None if the post has no text or is hidden from the viewer
    text_html: str | None
    tokens: list[TreeToken]
    # comments on the post that aren't deleted or removed
    count: int
    # the post is deleted or removed and the viewer can't see its content
    post_hidden: bool = False
    # earlier versions of the post, newest first. always empty for non-admins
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
        Post a comment. `parent_slug` is None unless it's a reply.

        Users who can lock posts can comment on locked ones. The same goes for replying to locked
        comments.
        """
        if actor.banned:
            raise Banned
        parent = None
        if parent_slug is not None:
            parent = await get_comment(self.session, post, parent_slug, with_users=True)
            # admins can see a deleted parent but can't reply to it either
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
        else:
            tag_error = added_comment_tags_error(old=[], new=tag_list)
            if tag_error is not None:
                errors["tags"] = tag_error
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
        # needs the slug that create_comment assigns
        comment.text_html = render_markdown(
            comment.text or "", comment.markdown_id_prefix, await list_group_paths(self.session)
        )
        await refresh_post_activity(self.session, {post.id})
        await notify_comment(self.session, comment=comment, post=post, parent=parent)
        await self.session.commit()
        return comment

    async def delete_comment(self, *, actor: Viewer, post: Post, slug: str) -> Comment:
        """Delete the user's own comment and close its reports."""
        # locked so a concurrent report waits and then sees the comment is deleted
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
        Edit the user's own comment, even if the post or parent is deleted.

        After the edit grace period, the earlier version is saved and text changes mark the
        comment as edited.
        """
        # locked so the comment can't be deleted mid-edit
        comment = await get_comment(self.session, post, slug, lock=True, with_users=True)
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
        else:
            tag_error = added_comment_tags_error(old=comment.tags, new=tag_list)
            if tag_error is not None:
                errors["tags"] = tag_error
        if normalized_text is None or errors:
            values = {"text": normalized_text or "", "tags": "\n".join(tag_list)}
            raise CommentEditInvalid(comment.slug, comment.tags, values, errors)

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
        Return a comment's Markdown source.

        A deleted or removed post doesn't hide its comments.
        """
        comment = await get_comment(self.session, post, slug)
        if comment is None or comment.text is None or not comment.visible_to(viewer):
            raise CommentNotFound(slug)
        return comment.text

    async def thread(
        self, post: Post, viewer: Viewer | None, last_visit: datetime | None = None
    ) -> Thread:
        """
        Return a post's rendered text and its comment tree as `viewer` sees them.

        Hidden comments are left out unless a visible one is below them. Admin-deleted comments
        also stay for their author and for mods who can remove comments, who see a "Deleted by an
        admin" notice.

        Text without stored HTML is rendered but not saved. If `last_visit` is None, comments
        aren't marked as new or collapsed.
        """
        comments = await list_comments(self.session, post)
        post_visible = post.visible_to(viewer)
        visible = {c.id for c in comments if c.visible_to(viewer)}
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
        """Return a comment's HTML. None if it's hidden from `viewer`."""
        if not comment.visible_to(viewer):
            return None
        if comment.text_html is not None:
            return comment.text_html
        return render_markdown(
            comment.text or "", comment.markdown_id_prefix, await list_group_paths(self.session)
        )
