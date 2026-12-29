"""Ignored posts."""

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
    posts: list[Post]
    # None on the last page
    next_after: TimeCursor | None
    # how many new comments each post has, by post id. posts without any are left out
    new_comments: dict[int, int]
    # None on the first page
    prev_before: TimeCursor | None = None


class IgnoreService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def ignore_post(self, actor: Viewer, slug: str) -> Post:
        """Ignore a post. Ignoring it again keeps the time it was first ignored."""
        post = await get_post(self.session, slug)
        if post is None or not post.visible_to(actor):
            raise PostNotFound(slug)
        await add_post_ignore(self.session, user_id=actor.id, post_id=post.id, at=datetime.now(UTC))
        await self.session.commit()
        return post

    async def unignore_post(self, actor: Viewer, slug: str) -> Post:
        """
        Stop ignoring a post, if it was ignored.

        This works on posts the user can't see so they can be cleared from the ignored list.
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
        """List the viewer's ignored posts, most recently ignored first."""
        page = await list_ignored_posts(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in page.posts]
        )
        return IgnorePage(page.posts, page.next_after, new_comments, page.prev_before)

    async def ignored(self, viewer: Viewer | None, posts: Iterable[Post]) -> frozenset[int]:
        """Get the ids of the posts in `posts` that the viewer ignored."""
        if viewer is None:
            return frozenset()
        return frozenset(
            await list_ignored_post_ids(
                self.session, user_id=viewer.id, post_ids=[post.id for post in posts]
            )
        )
