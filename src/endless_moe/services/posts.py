"""Posts, post listings and visits."""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.comments import list_user_comments
from endless_moe.data.group_listing_defaults import get_group_listing_default
from endless_moe.data.group_subscriptions import list_subscribed_group_ids
from endless_moe.data.groups import (
    GroupNotFound,
    get_group,
    group_has_subgroups,
    list_group_paths,
    list_groups,
    list_subtree_group_ids,
)
from endless_moe.data.listing_ignores import listing_ignores_apply
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.post_log import record_post_log_entry
from endless_moe.data.post_visits import (
    count_new_comments,
    get_previous_post_visit,
    record_post_visit,
)
from endless_moe.data.posts import (
    PostNotFound,
    PostPage,
    add_post_edit,
    create_post,
    get_post,
    list_posts,
    list_user_posts,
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
from endless_moe.data.reports import close_open_reports
from endless_moe.data.user_activity import list_user_items
from endless_moe.data.users import UserNotFound, get_user_by_username
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.lib.markdown import plain_excerpt, render_markdown
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.comment import Comment
from endless_moe.models.group import Group
from endless_moe.models.listing import ListingFilter, ListingPeriod, ListingView, PostSort
from endless_moe.models.mod_action import ModAction, validate_reason
from endless_moe.models.post import (
    Post,
    validate_link,
    validate_text,
    validate_title,
)
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.tags import validate_tags
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.notifications import notify_post, sync_post_mentions
from endless_moe.services.tags import added_post_tags_error, normalize_tags

POSTS_PER_PAGE = 25


@dataclass(frozen=True)
class GroupListing:
    """
    `view` is the sort and period being shown. `default_view` is what the group's plain URL opens
    with.

    `has_own_default` is False when that comes from the viewer's home default. `has_subgroups` is
    always False when logged out because subgroups are already included.
    """

    group: Group
    page: PostPage
    has_subgroups: bool
    view: ListingView = field(default_factory=ListingView)
    default_view: ListingView = field(default_factory=ListingView)
    has_own_default: bool = False


@dataclass(frozen=True)
class UserPage:
    """
    Items are newest first.

    `new_comments` maps post ids to counts and skips posts without new comments.
    """

    items: list[Post | Comment]
    next_after: TimeCursor | None
    new_comments: dict[int, int]
    prev_before: TimeCursor | None = None


def title_locked(grace: timedelta) -> str:
    seconds = int(grace.total_seconds())
    amount, unit = (seconds // 60, "minute") if seconds % 60 == 0 else (seconds, "second")
    return f"Titles can only be changed in the first {amount} {unit}{'' if amount == 1 else 's'}."


class SubmissionInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"submission invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


class PostEditInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form. `post` is unchanged."""

    def __init__(self, post: Post, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"post edit invalid: {', '.join(errors)}")
        self.post = post
        self.values = values
        self.errors = errors


class PostingRestricted(NotAllowed):
    def __init__(self, path: str) -> None:
        super().__init__(f"posting in {path} is restricted")
        self.path = path


class NotPostAuthor(NotAllowed):
    def __init__(self, slug: str) -> None:
        super().__init__(f"not the author of post {slug}")
        self.slug = slug


def _validate(
    title: str, link: str | None, text: str | None, tags: list[str] | None
) -> tuple[str | None, dict[str, str]]:
    """Clean up `link` and collect the field errors. Tags are skipped when None."""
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
    if tags is not None:
        try:
            validate_tags(tags)
        except ValueError as error:
            errors["tags"] = str(error)
    return link, errors


def _locked_tag_error(post: Post, tags: list[str]) -> str | None:
    """Check that the author isn't removing a tag a mod added or adding back one a mod removed."""
    for tag in post.pinned_tags:
        if tag not in tags:
            return f'Tag "{tag}" was added by a moderator and can\'t be removed.'
    for tag in tags:
        if tag in post.barred_tags:
            return f'Tag "{tag}" was removed by a moderator and can\'t be added.'
    return None


async def _own_tags_error(
    session: AsyncSession, actor: Viewer, post: Post, tags: list[str]
) -> str | None:
    try:
        validate_tags(tags)
    except ValueError as error:
        return str(error)
    return _locked_tag_error(post, tags) or await added_post_tags_error(
        session, actor=actor, old=post.tags, new=tags
    )


async def _record_own_tags_edit(
    session: AsyncSession, post: Post, actor_id: int, tags: list[str]
) -> None:
    """Log a tag edit made after the grace period. Reordering isn't logged."""
    if set(tags) != set(post.tags):
        await record_post_log_entry(
            session,
            action=PostLogAction.POST_TAGS_EDITED,
            actor_id=actor_id,
            post_id=post.id,
            details={"old": list(post.tags), "new": tags},
        )


class PostService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def submit_group(self, actor: Viewer, path: str) -> Group:
        """Look up a group and check that `actor` can post in it."""
        if actor.banned:
            raise Banned
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        if not group.may_post(actor):
            raise PostingRestricted(group.path)
        return group

    async def submit(
        self, *, actor: Viewer, group_path: str, title: str, link: str, text: str, tags: str
    ) -> Post:
        group = await self.submit_group(actor, group_path)
        limit_key = rate_limit_key("post", str(actor.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.post_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))

        title = title.strip()
        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        normalized_link, errors = _validate(title, normalize_link(link), normalized_text, tag_list)
        if "tags" not in errors:
            tag_error = await added_post_tags_error(self.session, actor=actor, old=[], new=tag_list)
            if tag_error is not None:
                errors["tags"] = tag_error
        if errors:
            values = {
                "title": title,
                "link": normalized_link or "",
                "text": normalized_text or "",
                "tags": "\n".join(tag_list),
            }
            raise SubmissionInvalid(values, errors)

        post = await create_post(
            self.session,
            group=group,
            user_id=actor.id,
            title=title,
            link=normalized_link,
            text=normalized_text,
            tags=tag_list,
        )
        if post.text is not None:
            # rendering uses the post's slug, which create_post assigns
            post.text_html = render_markdown(
                post.text, post.markdown_id_prefix, await list_group_paths(self.session)
            )
            post.excerpt = plain_excerpt(post.text_html)
            await notify_post(self.session, post=post)
        await self.session.commit()
        # after the commit so failed attempts don't count
        await count_attempt(self.redis, limit_key)
        return post

    async def delete_post(self, *, actor: Viewer, slug: str) -> Post:
        """Delete your own post. Reports on it are closed but reports on its comments stay open."""
        # locked so it can't be reported mid-delete
        post = await get_post(self.session, slug, lock=True)
        # only the author can tell that a deleted post existed
        if post is None or (post.deleted_at is not None and post.user_id != actor.id):
            raise PostNotFound(slug)
        if post.user_id != actor.id:
            raise NotPostAuthor(post.slug)
        if post.deleted_at is None:
            now = datetime.now(UTC)
            post.deleted_at = now
            await close_open_reports(
                self.session,
                post_id=post.id,
                outcome=ReportOutcome.DELETED,
                closed_by_id=None,
                at=now,
            )
            await self.session.commit()
        return post

    async def edit_post(
        self, *, actor: Viewer, slug: str, title: str | None, text: str, tags: str
    ) -> Post:
        """
        Edit your own post. A `title` of None leaves it alone.

        After the grace period the old text is saved and the post is marked as edited. Title and tag
        changes are logged. Changing the title needs `Grant.EDIT_TITLE` by then.
        """
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if post.user_id != actor.id:
            raise NotPostAuthor(post.slug)
        # only purged posts lose their title and those are already deleted
        assert post.title is not None
        now = datetime.now(UTC)
        grace = post.in_edit_grace(now, self.settings.edit_grace)

        new_title = post.title if title is None else title.strip()
        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        _, errors = _validate(new_title, None, normalized_text, None)
        if new_title != post.title and not grace and not actor.may(Grant.EDIT_TITLE):
            errors["title"] = title_locked(self.settings.edit_grace)
        tag_error = await _own_tags_error(self.session, actor, post, tag_list)
        if tag_error is not None:
            errors["tags"] = tag_error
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
            # only text edits save a version. tag and title changes go in the post log
            if text_changed:
                add_post_edit(self.session, post, at=now)
                post.edited_at = now
            await _record_own_tags_edit(self.session, post, actor.id, tag_list)
            if new_title != post.title:
                await record_post_log_entry(
                    self.session,
                    action=PostLogAction.POST_TITLE_EDITED,
                    actor_id=actor.id,
                    post_id=post.id,
                    details={"old": post.title, "new": new_title},
                )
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
            post.excerpt = None if post.text_html is None else plain_excerpt(post.text_html)
            await sync_post_mentions(self.session, post=post)
        await self.session.commit()
        return post

    async def edit_post_tags(self, *, actor: Viewer, slug: str, tags: str) -> Post:
        """Edit the tags of your own post. Changes after the grace period are logged."""
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if post.user_id != actor.id:
            raise NotPostAuthor(post.slug)
        tag_list = normalize_tags(tags)
        tag_error = await _own_tags_error(self.session, actor, post, tag_list)
        if tag_error is not None:
            raise PostEditInvalid(post, {"tags": "\n".join(tag_list)}, {"tags": tag_error})
        if tag_list == post.tags:
            return post
        if not post.in_edit_grace(datetime.now(UTC), self.settings.edit_grace):
            await _record_own_tags_edit(self.session, post, actor.id, tag_list)
        post.tags = tag_list
        await self.session.commit()
        return post

    async def edit_post_by_grant(
        self,
        *,
        actor: Viewer,
        slug: str,
        title: str | None,
        tags: str | None,
        reason: str,
        origin: Origin,
    ) -> Post:
        """
        Edit the title or tags of someone else's post. None means the form didn't have that field.

        Tags added here are pinned and removed ones are barred, which stops the author from changing
        them back. The post isn't marked as edited.
        """
        post = await get_post(self.session, slug, lock=True)
        if post is None or post.deleted_at is not None or not post.visible_to(actor):
            raise PostNotFound(slug)
        # authors have to use edit_post even if they have the grant
        if (
            post.user_id == actor.id
            or (title is None and tags is None)
            or (title is not None and not actor.may(Grant.EDIT_TITLE))
            or (tags is not None and not actor.may(Grant.EDIT_TAGS))
        ):
            raise NotAllowed(f"grant edit refused on post {post.slug}")
        # only purged posts lose their title and those are already deleted
        assert post.title is not None

        values = {"reason": reason.strip()}
        errors = {}
        if title is not None:
            title = title.strip()
            values["title"] = title
            try:
                validate_title(title)
            except ValueError as error:
                errors["title"] = str(error)
        tag_list = None
        if tags is not None:
            tag_list = normalize_tags(tags)
            values["tags"] = "\n".join(tag_list)
            try:
                validate_tags(tag_list)
            except ValueError as error:
                errors["tags"] = str(error)
            else:
                tag_error = await added_post_tags_error(
                    self.session, actor=actor, old=post.tags, new=tag_list
                )
                if tag_error is not None:
                    errors["tags"] = tag_error
        try:
            normalized_reason = validate_reason(reason)
        except ValueError as error:
            errors["reason"] = str(error)
        if errors:
            raise PostEditInvalid(post, values, errors)

        changes: list[tuple[PostLogAction, ModAction, AuditAction, dict[str, object]]] = []
        if tag_list is not None:
            added = [tag for tag in tag_list if tag not in post.tags]
            removed = [tag for tag in post.tags if tag not in tag_list]
            if added or removed:
                details: dict[str, object] = {"old": list(post.tags), "new": tag_list}
                post.tags = tag_list
                post.pinned_tags = [tag for tag in post.pinned_tags if tag not in removed] + [
                    tag for tag in added if tag not in post.pinned_tags
                ]
                post.barred_tags = [tag for tag in post.barred_tags if tag not in added] + [
                    tag for tag in removed if tag not in post.barred_tags
                ]
                changes.append(
                    (
                        PostLogAction.POST_TAGS_EDITED,
                        ModAction.POST_TAGS_EDITED,
                        AuditAction.POST_TAGS_EDITED,
                        details,
                    )
                )
        if title is not None and title != post.title:
            details = {"old": post.title, "new": title}
            post.title = title
            changes.append(
                (
                    PostLogAction.POST_TITLE_EDITED,
                    ModAction.POST_TITLE_EDITED,
                    AuditAction.POST_TITLE_EDITED,
                    details,
                )
            )
        if not changes:
            return post

        for log_action, mod_action, audit_action, change in changes:
            entry = await record_post_log_entry(
                self.session,
                action=log_action,
                actor_id=actor.id,
                post_id=post.id,
                details=change,
            )
            action = await record_mod_action(
                self.session,
                action=mod_action,
                actor_id=actor.id,
                post_id=post.id,
                post_log_entry_id=entry.id,
                reason=normalized_reason,
            )
            record_audit_event(
                self.session,
                action=audit_action,
                origin=origin,
                actor_id=actor.id,
                target_user_id=post.user_id,
                details={"mod_action_id": action.id},
            )
        await self.session.commit()
        return post

    async def post_source(self, slug: str, viewer: Viewer | None) -> tuple[Post, str]:
        """Get a post's Markdown. Posts without text count as not found."""
        post = await get_post(self.session, slug)
        if post is None or post.text is None or not post.visible_to(viewer):
            raise PostNotFound(slug)
        return post, post.text

    async def post_body(self, slug: str, viewer: Viewer | None) -> tuple[Post, str]:
        """
        Get a post's HTML, rendering it now if it isn't stored.

        Posts without text count as not found.
        """
        post = await get_post(self.session, slug)
        if post is None or post.text is None or not post.visible_to(viewer):
            raise PostNotFound(slug)
        if post.text_html is not None:
            return post, post.text_html
        return post, render_markdown(
            post.text, post.markdown_id_prefix, await list_group_paths(self.session)
        )

    async def record_visit(self, post: Post, viewer: Viewer) -> datetime | None:
        """Save a visit, dated `visit_lookback` ago, and return the date of the one before."""
        previous = await record_post_visit(
            self.session,
            user_id=viewer.id,
            post_id=post.id,
            at=datetime.now(UTC) - self.settings.visit_lookback,
        )
        await self.session.commit()
        return previous

    async def previous_visit(self, post: Post, viewer: Viewer) -> datetime | None:
        return await get_previous_post_visit(self.session, user_id=viewer.id, post_id=post.id)

    async def _with_viewer_state(
        self, page: PostPage, viewer: Viewer | None, listing_filter: ListingFilter | None
    ) -> PostPage:
        if viewer is None:
            return page
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in page.posts]
        )
        ignores_apply = await listing_ignores_apply(
            self.session, user_id=viewer.id, viewed=listing_filter
        )
        return replace(page, new_comments=new_comments, ignores_apply=ignores_apply)

    async def front_page(
        self,
        after: str | None,
        before: str | None,
        sort: PostSort,
        period: ListingPeriod,
        viewer: Viewer | None,
        *,
        listing_filter: ListingFilter | None = None,
        all_groups: bool = False,
        unfiltered: bool = False,
    ) -> PostPage:
        """
        List posts from the viewer's subscribed groups.

        Posts from every group are listed if `all_groups` is set or the viewer is logged out.

        Ignored posts are hidden. Posts with ignored tags or domains are too unless `unfiltered` is
        set.
        """
        window = period.window
        since = None if window is None else datetime.now(UTC) - window
        page = await list_posts(
            self.session,
            limit=POSTS_PER_PAGE,
            group_ids=None
            if viewer is None or all_groups
            else await list_subscribed_group_ids(self.session, user_id=viewer.id),
            after=after,
            before=before,
            sort=sort,
            since=since,
            ignored_by=None if viewer is None else viewer.id,
            listing_ignores_of=None if viewer is None or unfiltered else viewer.id,
            listing_filter=listing_filter,
        )
        return await self._with_viewer_state(page, viewer, listing_filter)

    async def group_page(
        self,
        path: str,
        after: str | None,
        before: str | None,
        view: ListingView | None,
        viewer: Viewer | None,
        *,
        all_subgroups: bool,
        listing_filter: ListingFilter | None = None,
        unfiltered: bool = False,
    ) -> GroupListing:
        """
        Get a group and a page of its posts.

        Ignored posts are hidden. Posts with ignored tags or domains are too unless `unfiltered` is
        set.

        Only subscribed subgroups are included unless `all_subgroups` is set or the viewer is logged
        out. A `view` of None uses the viewer's default for the group and falls back to their home
        default.
        """
        group = await get_group(self.session, path)
        if group is None:
            raise GroupNotFound(path)
        own_default = None
        default_view = ListingView()
        if viewer is not None:
            own_default = await get_group_listing_default(
                self.session, user_id=viewer.id, group_id=group.id
            )
            default_view = own_default or viewer.preferences.home_view
        used_view = view or default_view
        window = used_view.period.window
        since = None if window is None else datetime.now(UTC) - window
        page = await list_posts(
            self.session,
            limit=POSTS_PER_PAGE,
            group_ids=await list_subtree_group_ids(
                self.session,
                path=group.path,
                subscribed_by=None if viewer is None or all_subgroups else viewer.id,
            ),
            after=after,
            before=before,
            sort=used_view.sort,
            since=since,
            ignored_by=None if viewer is None else viewer.id,
            listing_ignores_of=None if viewer is None or unfiltered else viewer.id,
            listing_filter=listing_filter,
        )
        return GroupListing(
            group,
            await self._with_viewer_state(page, viewer, listing_filter),
            has_subgroups=viewer is not None
            and await group_has_subgroups(self.session, path=group.path),
            view=used_view,
            default_view=default_view,
            has_own_default=own_default is not None,
        )

    async def user_page(
        self,
        username: str,
        kind: ItemKind | None,
        after: TimeCursor | None,
        before: TimeCursor | None,
        viewer: Viewer,
    ) -> tuple[User, UserPage]:
        """
        Get a user and a page of their posts, their comments or both if `kind` is None.

        Removed items only show for the user themselves and mods who can remove that kind of item.
        """
        user = await get_user_by_username(self.session, username)
        if user is None:
            raise UserNotFound(username)
        own = viewer.id == user.id
        if kind is None:
            item_page = await list_user_items(
                self.session,
                user_id=user.id,
                limit=POSTS_PER_PAGE,
                after=after,
                before=before,
                include_hidden_posts=own or viewer.may(Grant.POST_REMOVE),
                include_hidden_comments=own or viewer.may(Grant.COMMENT_REMOVE),
            )
            new_comments = await count_new_comments(
                self.session,
                user_id=viewer.id,
                post_ids=[item.id for item in item_page.items if isinstance(item, Post)],
            )
            return user, UserPage(
                item_page.items, item_page.next_after, new_comments, item_page.prev_before
            )
        if kind is ItemKind.COMMENT:
            comment_page = await list_user_comments(
                self.session,
                user_id=user.id,
                limit=POSTS_PER_PAGE,
                after=after,
                before=before,
                include_hidden=own or viewer.may(Grant.COMMENT_REMOVE),
            )
            return user, UserPage(
                list(comment_page.comments), comment_page.next_after, {}, comment_page.prev_before
            )
        post_page = await list_user_posts(
            self.session,
            user_id=user.id,
            limit=POSTS_PER_PAGE,
            after=after,
            before=before,
            include_hidden=own or viewer.may(Grant.POST_REMOVE),
        )
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in post_page.posts]
        )
        return user, UserPage(
            list(post_page.posts), post_page.next_after, new_comments, post_page.prev_before
        )

    async def post(self, slug: str) -> Post | None:
        return await get_post(self.session, slug)

    async def groups(self) -> list[Group]:
        return await list_groups(self.session)
