"""
Submitting, deleting and editing posts, recording visits, and reading listings: the operations
the post routes perform.

`submit`, `delete_post`, `edit_post`, `edit_post_by_grant` and `record_visit` commit their own
work; the primitives they call don't. The reads pass through to the primitives so routes never
take a session.

Successful posting is rate limited per user; two concurrent submits can exceed the limit by one.
"""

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
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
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
from endless_moe.services.tags import normalize_tags

POSTS_PER_PAGE = 25


@dataclass(frozen=True)
class GroupListing:
    """
    A group and a page of its posts. `has_subgroups` tells whether any group is under it; always
    `False` for a logged-out viewer, whose page includes every subgroup. `view` is the sort and
    period the page used, `default_view` what the group's bare URL opens with.
    `has_own_default` tells whether the viewer saved a default for this group, rather than
    following their home default.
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
    One page of a user's posts, comments, or both, newest first. `next_after` is the position of the
    last item on this page, `None` when this is the last page. `prev_before` is the position of
    the first item, `None` on the first page. `new_comments` maps post ids to the viewer's new
    comment counts; posts without new comments are left out.
    """

    items: list[Post | Comment]
    next_after: TimeCursor | None
    new_comments: dict[int, int]
    prev_before: TimeCursor | None = None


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

    `values` holds the form's fields as normalized, for re-rendering it: every field of the
    author's edit form, the tags of the author's tags form, or the submitted fields and `reason`
    of the grant-holder's. `post` is the post being edited, unchanged and with its group loaded.
    """

    def __init__(self, post: Post, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"post edit invalid: {', '.join(errors)}")
        self.post = post
        self.values = values
        self.errors = errors


class PostingRestricted(NotAllowed):
    """The actor may not post in the restricted group at `path`."""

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
    """
    Return `link` in the canonical form `validate_link` gives, and the field errors. `tags`
    `None` leaves the tags unchecked.
    """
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
    """Return the error for `tags` dropping a pinned tag or holding a barred one, if they do."""
    for tag in post.pinned_tags:
        if tag not in tags:
            return f'Tag "{tag}" was added by a moderator and can\'t be removed.'
    for tag in tags:
        if tag in post.barred_tags:
            return f'Tag "{tag}" was removed by a moderator and can\'t be added.'
    return None


def _own_tags_error(post: Post, tags: list[str]) -> str | None:
    """
    Return the error for `tags` set on `post` by its author: the tag limits first, then a dropped
    pinned tag or a barred one.
    """
    try:
        validate_tags(tags)
    except ValueError as error:
        return str(error)
    return _locked_tag_error(post, tags)


async def _record_own_tags_edit(
    session: AsyncSession, post: Post, actor_id: int, tags: list[str]
) -> None:
    """
    Write the post log entry for the author setting `post`'s tags to `tags` after the grace
    period, when a tag was added or removed; a reorder alone isn't logged.
    """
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
        """
        Return the group at `path`, case-insensitively, for `actor` to post in.

        Raises `Banned` for a banned user, `GroupNotFound` for an unknown `path`, and
        `PostingRestricted` when `actor` may not post there.
        """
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
        """
        Create and commit a post, raising `SubmissionInvalid` with every field error.

        Raises as `submit_group` does for a group `actor` can't post in; then `RateLimited`
        without checking the fields once the user has created `post_user_limit` posts in the
        window.
        """
        group = await self.submit_group(actor, group_path)
        limit_key = rate_limit_key("post", str(actor.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.post_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))

        title = title.strip()
        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        normalized_link, errors = _validate(title, normalize_link(link), normalized_text, tag_list)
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
            # needs the slug create_post assigns; flushed as an UPDATE by the commit
            post.text_html = render_markdown(
                post.text, post.markdown_id_prefix, await list_group_paths(self.session)
            )
            post.excerpt = plain_excerpt(post.text_html)
            await notify_post(self.session, post=post)
        await self.session.commit()
        # after the commit so only saved posts count toward the limit
        await count_attempt(self.redis, limit_key)
        return post

    async def delete_post(self, *, actor: Viewer, slug: str) -> Post:
        """
        Mark the post with `slug` deleted by its author, commit, and return it with its group.

        Deleting a deleted post changes nothing for its author. Raises `PostNotFound` for an
        unknown `slug`, or a deleted post `actor` didn't write; `NotPostAuthor` when `actor` didn't
        write a live one. Deleting closes the post's open reports as `deleted`, with no closer;
        reports on its comments stay. The row stays locked until the commit, so a concurrent
        report waits and then sees the post deleted.
        """
        post = await get_post(self.session, slug, lock=True)
        # to anyone but its author, a deleted post is the same as one that never existed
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
        Change the title, text and tags of the post with `slug` by its author, commit, and return
        it with its group. `title` `None` keeps the title.

        Raises `PostNotFound` for an unknown or deleted post, `NotPostAuthor` when `actor` didn't
        write it, and `PostEditInvalid` with every field error, including a changed title
        after the edit grace period unless `actor` may edit titles, and tags that drop a pinned
        tag or add a barred one. Changing nothing commits nothing. After the grace period, a
        text change first saves the earlier text and tags and sets `edited_at`, and a tag added
        or removed or a title changed writes a post log entry. The
        row stays locked until the commit, so a concurrent delete waits for it.
        """
        post = await get_post(self.session, slug, lock=True)
        # a deleted post can't be edited, the same as one that never existed
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if post.user_id != actor.id:
            raise NotPostAuthor(post.slug)
        # only a purge empties the title, and purged posts are deleted
        assert post.title is not None
        now = datetime.now(UTC)
        grace = post.in_edit_grace(now, self.settings.edit_grace)

        new_title = post.title if title is None else title.strip()
        normalized_text = normalize_text(text)
        tag_list = normalize_tags(tags)
        _, errors = _validate(new_title, None, normalized_text, None)
        if new_title != post.title and not grace and not actor.may(Grant.EDIT_TITLE):
            errors["title"] = title_locked(self.settings.edit_grace)
        tag_error = _own_tags_error(post, tag_list)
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
            # a version holds the text and the tags beside it; tag and title changes alone are
            # recorded in the post log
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
        """
        Change the tags of the post with `slug` by its author, commit, and return it with its
        group.

        Raises `PostNotFound` for an unknown or deleted post, `NotPostAuthor` when `actor` didn't
        write it, and `PostEditInvalid` with the tags error, as `edit_post` checks tags.
        Unchanged tags aren't committed. After the grace period, a tag added or removed writes a
        post log entry; the earlier version isn't saved and `edited_at` stays. The row stays
        locked until the commit, as in `edit_post`.
        """
        post = await get_post(self.session, slug, lock=True)
        # as in edit_post
        if post is None or post.deleted_at is not None:
            raise PostNotFound(slug)
        if post.user_id != actor.id:
            raise NotPostAuthor(post.slug)
        tag_list = normalize_tags(tags)
        tag_error = _own_tags_error(post, tag_list)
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
        Change the title and tags of the post with `slug` as a grant-holder, commit, and return
        it with its group. `None` means the form had no such field.

        Raises `PostNotFound` for an unknown or deleted post, or a removed one `actor` can't
        see; `NotAllowed` when the post is `actor`'s own, no field is given, or a field needs a
        grant `actor` lacks; and `PostEditInvalid` with every field error. Each changed field
        writes a post log entry, a `mod_actions` row linked to it holding `reason`, and an
        audit event naming that row. Added tags are pinned and removed ones barred. Changing
        nothing commits nothing. No version is saved and `edited_at` stays.
        """
        post = await get_post(self.session, slug, lock=True)
        # as in edit_post; a removed post `actor` can't see is unknown to them
        if post is None or post.deleted_at is not None or not post.visible_to(actor):
            raise PostNotFound(slug)
        # an author edits their own post through edit_post, grants or not
        if (
            post.user_id == actor.id
            or (title is None and tags is None)
            or (title is not None and not actor.may(Grant.EDIT_TITLE))
            or (tags is not None and not actor.may(Grant.EDIT_TAGS))
        ):
            raise NotAllowed(f"grant edit refused on post {post.slug}")
        # as in edit_post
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
        """
        Return the post with `slug` and its Markdown source, as `viewer` may see them.

        Raises `PostNotFound` for an unknown post, one without text, or one `viewer` can't see
        (`Post.visible_to`).
        """
        post = await get_post(self.session, slug)
        if post is None or post.text is None or not post.visible_to(viewer):
            raise PostNotFound(slug)
        return post, post.text

    async def post_body(self, slug: str, viewer: Viewer | None) -> tuple[Post, str]:
        """
        Return the post with `slug` and its rendered text: the stored HTML, or a live render when
        none is stored.

        Raises `PostNotFound` for an unknown post, one without text, or one `viewer` can't see
        (`Post.visible_to`).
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
        """
        Record `viewer` visiting `post` now, less the `visit_lookback` setting; return their
        previous visit's recorded time, if any.
        """
        previous = await record_post_visit(
            self.session,
            user_id=viewer.id,
            post_id=post.id,
            at=datetime.now(UTC) - self.settings.visit_lookback,
        )
        await self.session.commit()
        return previous

    async def previous_visit(self, post: Post, viewer: Viewer) -> datetime | None:
        """
        Return the recorded time of `viewer`'s visit to `post` before their last one, as
        `record_visit` returned it then; `None` if there is none.
        """
        return await get_previous_post_visit(self.session, user_id=viewer.id, post_id=post.id)

    async def _with_new_comments(self, page: PostPage, viewer: Viewer | None) -> PostPage:
        if viewer is None:
            return page
        new_comments = await count_new_comments(
            self.session, user_id=viewer.id, post_ids=[post.id for post in page.posts]
        )
        return replace(page, new_comments=new_comments)

    async def front_page(
        self,
        after: str | None,
        before: str | None,
        sort: PostSort,
        period: ListingPeriod,
        viewer: Viewer | None,
    ) -> PostPage:
        """
        Return a page of posts in the groups `viewer` subscribes to, or in every group when
        logged out, ordered by `sort`, created within `period`, with `viewer`'s new comment
        counts. Posts `viewer` ignored are left out. `after` and `before` page as in
        `list_posts`.

        Raises `PostNotFound` for an unknown `after` or `before`.
        """
        window = period.window
        since = None if window is None else datetime.now(UTC) - window
        page = await list_posts(
            self.session,
            limit=POSTS_PER_PAGE,
            group_ids=None
            if viewer is None
            else await list_subscribed_group_ids(self.session, user_id=viewer.id),
            after=after,
            before=before,
            sort=sort,
            since=since,
            ignored_by=None if viewer is None else viewer.id,
        )
        return await self._with_new_comments(page, viewer)

    async def group_page(
        self,
        path: str,
        after: str | None,
        before: str | None,
        view: ListingView | None,
        viewer: Viewer | None,
        *,
        all_subgroups: bool,
    ) -> GroupListing:
        """
        Return the group at `path` and a page of its posts, sorted and limited by `view`, with
        `viewer`'s new comment counts. A `view` of `None` means `viewer`'s default for the
        group, else their home default; logged out, activity and all time. Posts in the
        subgroups `viewer` subscribes to are included; with `all_subgroups`, or logged out, in
        every subgroup. Posts `viewer` ignored are left out. `after` and `before` page as in
        `list_posts`.

        Raises `GroupNotFound` for an unknown `path`, `PostNotFound` for an unknown `after` or
        `before`.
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
        )
        return GroupListing(
            group,
            await self._with_new_comments(page, viewer),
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
        Return the user named `username`, case-insensitively, and a page of their items of
        `kind` (posts and comments together when `None`), newest first, with `viewer`'s new
        comment counts on posts. Removed and admin-deleted posts are included when `viewer` is
        that user or holds `Grant.POST_REMOVE`; removed and admin-deleted comments when `viewer`
        is that user or holds `Grant.COMMENT_REMOVE`. `after` and `before` page as in
        `list_user_items`.

        Raises `UserNotFound` for an unknown `username`.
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
        """Return the post with `slug`, case-insensitively, with its group and author loaded."""
        return await get_post(self.session, slug)

    async def groups(self) -> list[Group]:
        """Return every group, ordered by path."""
        return await list_groups(self.session)
