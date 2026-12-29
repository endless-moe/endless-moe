"""Bookmarks on posts and comments."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.bookmarks import (
    add_comment_bookmark,
    add_post_bookmark,
    delete_comment_bookmark,
    delete_post_bookmark,
    list_bookmarked_comment_ids,
    list_bookmarked_comments,
    list_bookmarked_items,
    list_bookmarked_post_ids,
    list_bookmarked_posts,
)
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.post_visits import count_new_comments
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.posts import POSTS_PER_PAGE


@dataclass(frozen=True)
class BookmarkState:
    """Ids of the posts and comments on a page that the viewer has bookmarked."""

    post_ids: frozenset[int] = frozenset()
    comment_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class BookmarkPostPage:
    posts: list[Post]
    # None on the last page
    next_after: TimeCursor | None
    # how many new comments each post has, by post id. posts without any are left out
    new_comments: dict[int, int]
    # has every post on the page
    state: BookmarkState
    # None on the first page
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class BookmarkCommentPage:
    comments: list[Comment]
    # None on the last page
    next_after: TimeCursor | None
    # has every comment on the page
    state: BookmarkState
    # None on the first page
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class BookmarkItemPage:
    items: list[Post | Comment]
    # None on the last page
    next_after: TimeCursor | None
    # how many new comments each post has, by post id. posts without any are left out
    new_comments: dict[int, int]
    # has every item on the page
    state: BookmarkState
    # None on the first page
    prev_before: TimeCursor | None = None


class BookmarkService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def bookmark_post(self, actor: Viewer, slug: str) -> Post:
        """Bookmark a post. Bookmarking it again keeps the time of the first bookmark."""
        post = await get_post(self.session, slug)
        if post is None or not post.visible_to(actor):
            raise PostNotFound(slug)
        await add_post_bookmark(
            self.session, user_id=actor.id, post_id=post.id, at=datetime.now(UTC)
        )
        await self.session.commit()
        return post

    async def unbookmark_post(self, actor: Viewer, slug: str) -> Post:
        """
        Remove the bookmark on a post, if there is one.

        This works on posts the user can't see so they can be cleared from the bookmark list.
        """
        post = await get_post(self.session, slug)
        if post is None:
            raise PostNotFound(slug)
        await delete_post_bookmark(self.session, user_id=actor.id, post_id=post.id)
        await self.session.commit()
        return post

    async def bookmark_comment(self, actor: Viewer, post: Post, slug: str) -> Comment:
        """Bookmark a comment. Bookmarking it again keeps the time of the first bookmark."""
        comment = await get_comment(self.session, post, slug, with_users=True)
        if comment is None or not comment.visible_to(actor):
            raise CommentNotFound(slug)
        await add_comment_bookmark(
            self.session, user_id=actor.id, comment_id=comment.id, at=datetime.now(UTC)
        )
        await self.session.commit()
        return comment

    async def unbookmark_comment(self, actor: Viewer, post: Post, slug: str) -> Comment:
        """
        Remove the bookmark on a comment, if there is one.

        This works on comments the user can't see so they can be cleared from the bookmark list.
        """
        comment = await get_comment(self.session, post, slug, with_users=True)
        if comment is None:
            raise CommentNotFound(slug)
        await delete_comment_bookmark(self.session, user_id=actor.id, comment_id=comment.id)
        await self.session.commit()
        return comment

    async def posts_page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> BookmarkPostPage:
        """List the viewer's bookmarked posts, newest bookmark first."""
        page = await list_bookmarked_posts(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        post_ids = [post.id for post in page.posts]
        new_comments = await count_new_comments(self.session, user_id=viewer.id, post_ids=post_ids)
        return BookmarkPostPage(
            page.posts,
            page.next_after,
            new_comments,
            BookmarkState(frozenset(post_ids)),
            page.prev_before,
        )

    async def comments_page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> BookmarkCommentPage:
        """List the viewer's bookmarked comments, newest bookmark first."""
        page = await list_bookmarked_comments(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        return BookmarkCommentPage(
            page.comments,
            page.next_after,
            BookmarkState(comment_ids=frozenset(comment.id for comment in page.comments)),
            page.prev_before,
        )

    async def items_page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> BookmarkItemPage:
        """List the viewer's bookmarked posts and comments together, newest bookmark first."""
        page = await list_bookmarked_items(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        post_ids = [item.id for item in page.items if isinstance(item, Post)]
        comment_ids = [item.id for item in page.items if isinstance(item, Comment)]
        new_comments = await count_new_comments(self.session, user_id=viewer.id, post_ids=post_ids)
        return BookmarkItemPage(
            page.items,
            page.next_after,
            new_comments,
            BookmarkState(frozenset(post_ids), frozenset(comment_ids)),
            page.prev_before,
        )

    async def state(
        self,
        viewer: Viewer | None,
        *,
        posts: Iterable[Post] = (),
        comments: Iterable[Comment] = (),
    ) -> BookmarkState:
        """Get which of these posts and comments the viewer has bookmarked."""
        if viewer is None:
            return BookmarkState()
        post_ids = await list_bookmarked_post_ids(
            self.session, user_id=viewer.id, post_ids=[post.id for post in posts]
        )
        comment_ids = await list_bookmarked_comment_ids(
            self.session, user_id=viewer.id, comment_ids=[comment.id for comment in comments]
        )
        return BookmarkState(frozenset(post_ids), frozenset(comment_ids))
