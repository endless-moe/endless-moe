"""Bookmarking posts and comments, and the viewer's bookmark state for rendered items."""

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
    """Which of a page's posts and comments the viewer has bookmarked, by id."""

    post_ids: frozenset[int] = frozenset()
    comment_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class BookmarkPostPage:
    """
    One page of the viewer's bookmarked posts. `next_after` is the next page's cursor, `None`
    on the last page; `prev_before` is the previous page's cursor, `None` on the first page;
    `new_comments` maps post ids to the viewer's new comment counts, posts without new comments
    left out; `state` marks every listed post bookmarked.
    """

    posts: list[Post]
    next_after: TimeCursor | None
    new_comments: dict[int, int]
    state: BookmarkState
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class BookmarkCommentPage:
    """
    One page of the viewer's bookmarked comments. `next_after` is the next page's cursor,
    `None` on the last page; `prev_before` is the previous page's cursor, `None` on the first
    page; `state` marks every listed comment bookmarked.
    """

    comments: list[Comment]
    next_after: TimeCursor | None
    state: BookmarkState
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class BookmarkItemPage:
    """
    One page of the viewer's bookmarked posts and comments. `next_after` is the next page's
    cursor, `None` on the last page; `prev_before` is the previous page's cursor, `None` on the
    first page; `new_comments` maps post ids to the viewer's new comment counts, posts without
    new comments left out; `state` marks every listed item bookmarked.
    """

    items: list[Post | Comment]
    next_after: TimeCursor | None
    new_comments: dict[int, int]
    state: BookmarkState
    prev_before: TimeCursor | None = None


class BookmarkService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def bookmark_post(self, actor: Viewer, slug: str) -> Post:
        """
        Bookmark the post with `slug` for `actor` and return it; bookmarking it again keeps the
        first bookmark's time.

        Raises `PostNotFound` for an unknown post and a post `actor` can't see.
        """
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
        Remove `actor`'s bookmark of the post with `slug`, if any, and return the post; accepted
        on a post `actor` can't see, so a hidden post can leave the list.

        Raises `PostNotFound` for an unknown post.
        """
        post = await get_post(self.session, slug)
        if post is None:
            raise PostNotFound(slug)
        await delete_post_bookmark(self.session, user_id=actor.id, post_id=post.id)
        await self.session.commit()
        return post

    async def bookmark_comment(self, actor: Viewer, post: Post, slug: str) -> Comment:
        """
        Bookmark the comment on `post` with `slug` for `actor` and return it with its author
        and remover loaded; bookmarking it again keeps the first bookmark's time.

        Raises `CommentNotFound` for an unknown comment and a comment `actor` can't see.
        """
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
        Remove `actor`'s bookmark of the comment on `post` with `slug`, if any, and return the
        comment with its author and remover loaded; accepted on a comment `actor` can't see,
        so a hidden comment can leave the list.

        Raises `CommentNotFound` for an unknown comment.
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
        """
        Return a page of `viewer`'s bookmarked posts, newest bookmark first, starting after
        `after` or ending before `before`.
        """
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
        """
        Return a page of `viewer`'s bookmarked comments, newest bookmark first, starting after
        `after` or ending before `before`.
        """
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
        """
        Return a page of `viewer`'s bookmarked posts and comments, newest bookmark first,
        starting after `after` or ending before `before`.
        """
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
        """
        Return which of `posts` and `comments` `viewer` has bookmarked; empty for a logged-out
        viewer.
        """
        if viewer is None:
            return BookmarkState()
        post_ids = await list_bookmarked_post_ids(
            self.session, user_id=viewer.id, post_ids=[post.id for post in posts]
        )
        comment_ids = await list_bookmarked_comment_ids(
            self.session, user_id=viewer.id, comment_ids=[comment.id for comment in comments]
        )
        return BookmarkState(frozenset(post_ids), frozenset(comment_ids))
