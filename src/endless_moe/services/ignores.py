"""Ignored posts, tags and link domains."""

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
from endless_moe.data.listing_ignores import (
    add_listing_ignore,
    count_listing_ignores,
    delete_listing_ignore,
    has_listing_ignore,
    list_listing_ignores,
)
from endless_moe.data.post_visits import count_new_comments
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.listing import FilterKind, ListingFilter
from endless_moe.models.post import HOST_MAX_LENGTH, Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.posts import POSTS_PER_PAGE

# tags and domains together, per user. the page that lists them has no paging
LISTING_IGNORES_MAX = 1000


class ListingIgnoreLimitReached(Exception):
    """The user already ignores `LISTING_IGNORES_MAX` tags and domains."""


def can_be_ignored(listing_filter: ListingFilter) -> bool:
    """
    Check that a domain isn't longer than the host of a link can be. Tags always pass.

    A longer one could also be too long for the index of the ignores table.
    """
    return listing_filter.kind is not FilterKind.DOMAIN or (
        len(listing_filter.value) <= HOST_MAX_LENGTH
    )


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

    async def ignore_filter(self, actor: Viewer, ignored: ListingFilter) -> None:
        """
        Ignore a tag or domain. Ignoring it again keeps the time it was first ignored.

        Two requests at the same time can go slightly over the limit.
        """
        # checked before the limit so that ignoring something again works at the limit too
        if await has_listing_ignore(self.session, user_id=actor.id, ignored=ignored):
            return
        if await count_listing_ignores(self.session, user_id=actor.id) >= LISTING_IGNORES_MAX:
            raise ListingIgnoreLimitReached
        await add_listing_ignore(
            self.session, user_id=actor.id, ignored=ignored, at=datetime.now(UTC)
        )
        await self.session.commit()

    async def unignore_filter(self, actor: Viewer, ignored: ListingFilter) -> None:
        """Stop ignoring a tag or domain, if it was ignored."""
        await delete_listing_ignore(self.session, user_id=actor.id, ignored=ignored)
        await self.session.commit()

    async def filter_ignored(
        self, viewer: Viewer | None, listing_filter: ListingFilter | None
    ) -> bool | None:
        """
        Check if the viewer ignores the tag or domain a listing is filtered by.

        Ignored parents don't count.

        Returns None if there's nothing the viewer could ignore.
        """
        if viewer is None or listing_filter is None or not can_be_ignored(listing_filter):
            return None
        return await has_listing_ignore(self.session, user_id=viewer.id, ignored=listing_filter)

    async def ignored_filters(self, viewer: Viewer) -> list[ListingFilter]:
        """List the viewer's ignored tags and domains, most recently ignored first."""
        return await list_listing_ignores(self.session, user_id=viewer.id)
