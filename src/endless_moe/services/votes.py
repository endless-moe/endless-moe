"""Votes on posts and comments."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.post_visits import count_new_comments
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.data.users import lock_undeleted_user
from endless_moe.data.votes import (
    add_vote,
    count_votes,
    delete_vote,
    list_voted_comment_ids,
    list_voted_comments,
    list_voted_items,
    list_voted_post_ids,
    list_voted_posts,
    lock_item,
)
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.viewer import Viewer
from endless_moe.services.posts import POSTS_PER_PAGE


class VotingNotAllowed(NotAllowed):
    """
    The item is the actor's own, removed, deleted, or closed for voting.

    Also raised if the actor's account was deleted during the request.
    """

    def __init__(self, slug: str) -> None:
        super().__init__(f"can't vote on {slug}")
        self.slug = slug


@dataclass(frozen=True)
class VoteState:
    """Ids of the posts and comments on a page that the viewer can vote on."""

    open_post_ids: frozenset[int] = frozenset()
    open_comment_ids: frozenset[int] = frozenset()
    # the ones of those that the viewer voted on
    post_ids: frozenset[int] = frozenset()
    comment_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class VotePostPage:
    posts: list[Post]
    # None on the last page
    next_after: TimeCursor | None
    # how many new comments each post has, by post id. posts without any are left out
    new_comments: dict[int, int]
    state: VoteState
    # None on the first page
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class VoteCommentPage:
    comments: list[Comment]
    # None on the last page
    next_after: TimeCursor | None
    state: VoteState
    # None on the first page
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class VoteItemPage:
    items: list[Post | Comment]
    # None on the last page
    next_after: TimeCursor | None
    # how many new comments each post has, by post id. posts without any are left out
    new_comments: dict[int, int]
    state: VoteState
    # None on the first page
    prev_before: TimeCursor | None = None


def _can_vote(viewer: Viewer, item: Post | Comment, *, now: datetime, period: timedelta) -> bool:
    """Check whether `viewer` can vote on an item they can see. Bans are checked separately."""
    return (
        item.user_id != viewer.id
        and item.deleted_at is None
        and item.removed_at is None
        and item.voting_open(now, period)
    )


class VoteService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def vote_post(self, actor: Viewer, slug: str) -> Post:
        """Vote on a post. Voting again keeps the time of the first vote."""
        post = await self._post(actor, slug)
        await self._set_vote(actor, post, voted=True)
        return post

    async def unvote_post(self, actor: Viewer, slug: str) -> Post:
        """Withdraw the vote on a post, if there is one."""
        post = await self._post(actor, slug)
        await self._set_vote(actor, post, voted=False)
        return post

    async def vote_comment(self, actor: Viewer, post: Post, slug: str) -> Comment:
        """Vote on a comment. Voting again keeps the time of the first vote."""
        comment = await self._comment(actor, post, slug)
        await self._set_vote(actor, comment, voted=True)
        return comment

    async def unvote_comment(self, actor: Viewer, post: Post, slug: str) -> Comment:
        """Withdraw the vote on a comment, if there is one."""
        comment = await self._comment(actor, post, slug)
        await self._set_vote(actor, comment, voted=False)
        return comment

    async def posts_page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> VotePostPage:
        """List the posts the viewer voted on, newest vote first."""
        page = await list_voted_posts(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in page.posts]
        )
        state = await self.state(viewer, posts=page.posts)
        return VotePostPage(page.posts, page.next_after, new_comments, state, page.prev_before)

    async def comments_page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> VoteCommentPage:
        """List the comments the viewer voted on, newest vote first."""
        page = await list_voted_comments(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        state = await self.state(viewer, comments=page.comments)
        return VoteCommentPage(page.comments, page.next_after, state, page.prev_before)

    async def items_page(
        self, viewer: Viewer, after: TimeCursor | None, before: TimeCursor | None
    ) -> VoteItemPage:
        """List the posts and comments the viewer voted on together, newest vote first."""
        page = await list_voted_items(
            self.session, user_id=viewer.id, limit=POSTS_PER_PAGE, after=after, before=before
        )
        posts = [item for item in page.items if isinstance(item, Post)]
        comments = [item for item in page.items if isinstance(item, Comment)]
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in posts]
        )
        state = await self.state(viewer, posts=posts, comments=comments)
        return VoteItemPage(page.items, page.next_after, new_comments, state, page.prev_before)

    async def state(
        self,
        viewer: Viewer | None,
        *,
        posts: Iterable[Post] = (),
        comments: Iterable[Comment] = (),
    ) -> VoteState:
        """Get which of these posts and comments the viewer can vote on and which they voted on."""
        if viewer is None or viewer.banned:
            return VoteState()
        now = datetime.now(UTC)
        period = self.settings.voting_period
        open_post_ids = frozenset(
            post.id for post in posts if _can_vote(viewer, post, now=now, period=period)
        )
        open_comment_ids = frozenset(
            comment.id for comment in comments if _can_vote(viewer, comment, now=now, period=period)
        )
        post_ids = await list_voted_post_ids(
            self.session, user_id=viewer.id, post_ids=open_post_ids
        )
        comment_ids = await list_voted_comment_ids(
            self.session, user_id=viewer.id, comment_ids=open_comment_ids
        )
        return VoteState(
            open_post_ids, open_comment_ids, frozenset(post_ids), frozenset(comment_ids)
        )

    async def _post(self, actor: Viewer, slug: str) -> Post:
        if actor.banned:
            raise Banned
        post = await get_post(self.session, slug)
        if post is None or not post.visible_to(actor):
            raise PostNotFound(slug)
        return post

    async def _comment(self, actor: Viewer, post: Post, slug: str) -> Comment:
        if actor.banned:
            raise Banned
        comment = await get_comment(self.session, post, slug, with_users=True)
        if comment is None or not comment.visible_to(actor):
            raise CommentNotFound(slug)
        return comment

    async def _set_vote(self, actor: Viewer, item: Post | Comment, *, voted: bool) -> None:
        # without this lock, a vote saved while the account is being deleted could stay. it comes
        # before the item's lock because account deletion locks the user first too
        if not await lock_undeleted_user(self.session, actor.id):
            raise VotingNotAllowed(item.slug)
        await lock_item(self.session, item)
        now = datetime.now(UTC)
        # checked after the lock because the item can be closed, removed or deleted during the wait
        if not _can_vote(actor, item, now=now, period=self.settings.voting_period):
            raise VotingNotAllowed(item.slug)
        if voted:
            await add_vote(self.session, item, user_id=actor.id, at=now)
        else:
            await delete_vote(self.session, item, user_id=actor.id)
        item.vote_count = await count_votes(self.session, item)
        await self.session.commit()
