"""
Submitting, deleting and editing posts, and reading listings: the operations the post routes
perform.

`submit`, `delete_post` and `edit_post` commit their own work; the group and post primitives
they call don't. The reads pass
through to the primitives so routes never take a session.

Successful posting is rate limited per user; two concurrent submits can exceed the limit by one.
"""

from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.groups import GroupNotFound, get_group, list_group_paths, list_groups
from endless_moe.data.posts import (
    PostNotFound,
    PostPage,
    add_post_edit,
    create_post,
    get_post,
    list_posts,
    normalize_link,
    normalize_text,
)
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.users import UserNotFound, get_user_by_username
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
from endless_moe.services.tags import normalize_tags

POSTS_PER_PAGE = 25

NO_GROUP = "Choose a group to post in."


def title_locked(grace: timedelta) -> str:
    """Return the error for a title changed after `grace`, in whole minutes when it has them."""
    seconds = int(grace.total_seconds())
    amount, unit = (seconds // 60, "minute") if seconds % 60 == 0 else (seconds, "second")
    return f"Titles can only be changed in the first {amount} {unit}{'' if amount == 1 else 's'}."


class SubmissionInvalid(Exception):
    """
    Submission refused; `errors` maps form field names to messages.

    `values` holds every field as normalized, for re-rendering the form.
    """

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"submission invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


class PostEditInvalid(Exception):
    """
    Post edit refused; `errors` maps form field names to messages.

    `values` holds every field as normalized, for re-rendering the form. `post` is the post being
    edited, unchanged and with its group loaded.
    """

    def __init__(self, post: Post, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"post edit invalid: {', '.join(errors)}")
        self.post = post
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


class PostService:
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

        Deleting a deleted post changes nothing for its author. Raises `PostNotFound` for an
        unknown `slug`, or a deleted post `user` didn't write; `NotPostAuthor` when `user` didn't
        write a live one.
        """
        post = await get_post(self.session, slug)
        # to anyone but its author, a deleted post is the same as one that never existed
        if post is None or (post.deleted_at is not None and post.user_id != user.id):
            raise PostNotFound(slug)
        if post.user_id != user.id:
            raise NotPostAuthor(post.slug)
        if post.deleted_at is None:
            post.deleted_at = datetime.now(UTC)
            await self.session.commit()
        return post

    async def edit_post(
        self, *, user: User, slug: str, title: str | None, text: str, tags: str
    ) -> Post:
        """
        Change the title, text and tags of the post with `slug` by its author, commit, and return
        it with its group. `title` `None` keeps the title.

        Raises `PostNotFound` for an unknown or deleted post, `NotPostAuthor` when `user` didn't
        write it, and `PostEditInvalid` with every field error, including a changed title
        after the edit grace period. Changing nothing commits nothing. After the grace period, an
        edit first saves the earlier text and tags, and a text change sets `edited_at`. The row
        stays locked until the commit, so a concurrent delete waits for it.
        """
        post = await get_post(self.session, slug, lock=True)
        # a deleted post can't be edited, the same as one that never existed
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if post.user_id != user.id:
            raise NotPostAuthor(post.slug)
        # only a purge empties the title, and purged posts are deleted
        assert post.title is not None
        now = datetime.now(UTC)
        grace = post.in_edit_grace(now, self.settings.edit_grace)

        new_title = post.title if title is None else title.strip()
        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        _, errors = _validate(new_title, None, normalized_text, tag_list)
        if new_title != post.title and not grace:
            errors["title"] = title_locked(self.settings.edit_grace)
        if errors:
            values = {
                "title": new_title,
                "text": normalized_text or "",
                "tags": "\n".join(tag_list),
            }
            raise PostEditInvalid(post, values, errors)

        text_changed = normalized_text != post.text
        if new_title == post.title and not text_changed and tag_list == post.tags:
            return post
        if not grace:
            add_post_edit(self.session, post, at=now)
            if text_changed:
                post.edited_at = now
        post.title = new_title
        post.tags = tag_list
        if text_changed:
            post.text = normalized_text
            post.text_html = (
                None
                if normalized_text is None
                else render_markdown(
                    normalized_text,
                    post.markdown_id_prefix,
                    await list_group_paths(self.session),
                )
            )
        await self.session.commit()
        return post

    async def post_source(self, slug: str, *, viewer_is_admin: bool) -> tuple[Post, str]:
        """
        Return the post with `slug` and its Markdown source, as `viewer_is_admin` may see them.

        Raises `PostNotFound` for an unknown post, one without text, or one whose content the
        viewer can't see on its page: deleted, unless an admin views it before the purge.
        """
        post = await get_post(self.session, slug)
        # purged content is NULL, so admins see only what the purge hasn't erased
        if (
            post is None
            or post.text is None
            or (post.deleted_at is not None and not viewer_is_admin)
        ):
            raise PostNotFound(slug)
        return post, post.text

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
