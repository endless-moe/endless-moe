"""
Submitting posts and reading listings: the operations the post routes perform.

`submit` commits its own work; the group and post primitives it calls don't. The reads pass
through to the primitives so routes never take a session.

Successful posting is rate limited per user; two concurrent submits can exceed the limit by one.
"""

from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.errors import NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.group import Group
from endless_moe.models.post import (
    Post,
    validate_link,
    validate_text,
    validate_title,
)
from endless_moe.models.tags import validate_tags
from endless_moe.models.user import User
from endless_moe.services.groups import GroupNotFound, get_group, list_group_paths, list_groups
from endless_moe.services.posts import (
    PostNotFound,
    PostPage,
    create_post,
    get_post,
    list_posts,
    normalize_link,
    normalize_text,
)
from endless_moe.services.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.services.tags import normalize_tags
from endless_moe.services.users import UserNotFound, get_user_by_username

POSTS_PER_PAGE = 25

NO_GROUP = "Choose a group to post in."


class SubmissionInvalid(Exception):
    """
    Submission refused; `errors` maps form field names to messages.

    `values` holds every field as normalized, for re-rendering the form.
    """

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"submission invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


class NotPostAuthor(NotAllowed):
    def __init__(self, slug: str) -> None:
        super().__init__(f"not the author of post {slug}")
        self.slug = slug


def _validate(
    title: str, link: str | None, text: str | None, tags: list[str]
) -> tuple[str | None, dict[str, str]]:
    """Return `link` in the canonical form `validate_link` gives, and the field errors."""
    errors = {}
    try:
        validate_title(title)
    except ValueError as error:
        errors["title"] = str(error)
    if link is not None:
        try:
            link = validate_link(link)
        except ValueError as error:
            errors["link"] = str(error)
    if text is not None:
        try:
            validate_text(text)
        except ValueError as error:
            errors["text"] = str(error)
    try:
        validate_tags(tags)
    except ValueError as error:
        errors["tags"] = str(error)
    return link, errors


class PostingService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def submit(
        self, *, user: User, group_path: str, title: str, link: str, text: str, tags: str
    ) -> Post:
        """
        Create and commit a post, raising `SubmissionInvalid` with every field error.

        Raises `RateLimited` without checking the fields once the user has created
        `post_user_limit` posts in the window.
        """
        limit_key = rate_limit_key("post", str(user.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.post_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))

        title = title.strip()
        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        normalized_link, errors = _validate(title, normalize_link(link), normalized_text, tag_list)
        group = await get_group(self.session, group_path)
        if group is None:
            errors["group"] = NO_GROUP
        if group is None or errors:
            values = {
                "group": group_path,
                "title": title,
                "link": normalized_link or "",
                "text": normalized_text or "",
                "tags": "\n".join(tag_list),
            }
            raise SubmissionInvalid(values, errors)

        post = await create_post(
            self.session,
            group=group,
            user=user,
            title=title,
            link=normalized_link,
            text=normalized_text,
            tags=tag_list,
        )
        if post.text is not None:
            # needs the slug create_post assigns; flushed as an UPDATE by the commit
            post.text_html = render_markdown(
                post.text, post.markdown_id_prefix, await list_group_paths(self.session)
            )
        await self.session.commit()
        # after the commit so only saved posts count toward the limit
        await count_attempt(self.redis, limit_key)
        return post

    async def delete_post(self, *, user: User, slug: str) -> Post:
        """
        Mark the post with `slug` deleted by its author, commit, and return it with its group.

        Deleting a deleted post changes nothing. Raises `PostNotFound` for an unknown `slug`,
        `NotPostAuthor` when `user` didn't write it.
        """
        post = await get_post(self.session, slug)
        if post is None:
            raise PostNotFound(slug)
        if post.user_id != user.id:
            raise NotPostAuthor(post.slug)
        if post.deleted_at is None:
            post.deleted_at = datetime.now(UTC)
            await self.session.commit()
        return post

    async def front_page(self, after: str | None) -> PostPage:
        """Return a page of every group's posts; raises `PostNotFound` for an unknown `after`."""
        return await list_posts(self.session, limit=POSTS_PER_PAGE, after=after)

    async def group_page(self, path: str, after: str | None) -> tuple[Group, PostPage]:
        """
        Return the group at `path` and a page of its posts, subgroups included.

        Raises `GroupNotFound` for an unknown `path`, `PostNotFound` for an unknown `after`.
        """
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        page = await list_posts(self.session, limit=POSTS_PER_PAGE, group=group, after=after)
        return group, page

    async def user_page(self, username: str, after: str | None) -> tuple[User, PostPage]:
        """
        Return the user named `username`, case-insensitively, and a page of their posts.

        Raises `UserNotFound` for an unknown `username`, `PostNotFound` for an unknown `after`.
        """
        user = await get_user_by_username(self.session, username)
        if user is None:
            raise UserNotFound(username)
        page = await list_posts(self.session, limit=POSTS_PER_PAGE, user=user, after=after)
        return user, page

    async def post(self, slug: str) -> Post | None:
        """Return the post with `slug`, case-insensitively, with its group and author loaded."""
        return await get_post(self.session, slug)

    async def groups(self) -> list[Group]:
        """Return every group, ordered by path."""
        return await list_groups(self.session)
