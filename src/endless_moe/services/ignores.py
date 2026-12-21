"""Ignoring posts, and the viewer's ignored posts among rendered ones."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.ignores import (
    add_post_ignore,
    delete_post_ignore,
    list_ignored_post_ids,
    list_ignored_posts,
)
from endless_moe.data.post_visits import count_new_comments
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.post import Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.posts import POSTS_PER_PAGE


@dataclass(frozen=True)
class IgnorePage:
    """
    One page of the viewer's ignored posts. `next_after` is the next page's cursor, `None` on
    the last page; `prev_before` is the previous page's cursor, `None` on the first page;
    `new_comments` maps post ids to the viewer's new comment counts, posts without new comments
    left out.
    """

    posts: list[Post]
    next_after: TimeCursor | None
    new_comments: dict[int, int]
    prev_before: TimeCursor | None = None


class IgnoreService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def ignore_post(self, actor: Viewer, slug: str) -> Post:
        """
        Ignore the post with `slug` for `actor` and return it; ignoring it again keeps the
        first ignore's time.

        Raises `PostNotFound` for an unknown post and a post `actor` can't see.
        """
        post = await get_post(self.session, slug)
        if post is None or not post.visible_to(actor):
            raise PostNotFound(slug)
        await add_post_ignore(self.session, user_id=actor.id, post_id=post.id, at=datetime.now(UTC))
        await self.session.commit()
        return post

    async def unignore_post(self, actor: Viewer, slug: str) -> Post:
        """
        Remove `actor`'s ignore of the post with `slug`, if any, and return the post; accepted
        on a post `actor` can't see, so a hidden post can leave the list.

        Raises `PostNotFound` for an unknown post.
        """
        post = await get_post(self.session, slug)
        if post is None:
            raise PostNotFound(slug)
        await delete_post_ignore(self.session, user_id=actor.id, post_id=post.id)
        await self.session.commit()
        return post

    async def page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> IgnorePage:
        """
        Return a page of `viewer`'s ignored posts, newest ignore first, starting after `after`
        or ending before `before`.
        """
        page = await list_ignored_posts(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in page.posts]
        )
        return IgnorePage(page.posts, page.next_after, new_comments, page.prev_before)

    async def ignored(self, viewer: Viewer | None, posts: Iterable[Post]) -> frozenset[int]:
        """Return the ids of those of `posts` `viewer` ignored; empty for a logged-out viewer."""
        if viewer is None:
            return frozenset()
        return frozenset(
            await list_ignored_post_ids(
                self.session, user_id=viewer.id, post_ids=[post.id for post in posts]
            )
        )
