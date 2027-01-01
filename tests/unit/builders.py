"""Builders for test data. They return valid objects and any listed field can be overridden."""

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import TypedDict, Unpack

from endless_moe.models import Comment, CommentEdit, Group, ListedTag, Post, User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import Thread
from endless_moe.services.mod_log import LogEntry

_DEFAULT_PREFERENCES = Preferences()


class UserFields(TypedDict, total=False):
    id: int
    slug: str
    username: str | None
    password_hash: str | None
    email_hash: str | None
    email_note: str | None
    created_at: datetime
    deleted_at: datetime | None
    is_admin: bool
    invites_available: int


class PostFields(TypedDict, total=False):
    id: int
    slug: str
    title: str | None
    link: str | None
    text: str | None
    text_html: str | None
    excerpt: str | None
    tags: list[str]
    pinned_tags: list[str]
    barred_tags: list[str]
    comment_count: int
    vote_count: int
    voting_closed: bool
    created_at: datetime
    last_activity_at: datetime
    edited_at: datetime | None
    locked_at: datetime | None
    distinguished_as: str | None
    deleted_at: datetime | None
    admin_deleted: bool
    removed_at: datetime | None
    removed_by: User | None
    removed_by_id: int | None
    removal_reason: str | None
    group: Group
    group_id: int
    user: User
    user_id: int


class CommentFields(TypedDict, total=False):
    id: int
    slug: str
    parent_id: int | None
    depth: int
    text: str | None
    text_html: str | None
    tags: list[str]
    vote_count: int
    voting_closed: bool
    created_at: datetime
    edited_at: datetime | None
    locked_at: datetime | None
    lock_reason: str | None
    distinguished_as: str | None
    deleted_at: datetime | None
    admin_deleted: bool
    removed_at: datetime | None
    removed_by: User | None
    removed_by_id: int | None
    removal_reason: str | None
    post: Post
    post_id: int
    user: User
    user_id: int


class ListedTagFields(TypedDict, total=False):
    id: int
    slug: str
    path: str
    description: str | None
    hue: int | None
    any_subtag: bool
    mod_only: bool
    retired_at: datetime | None


class LogEntryFields(TypedDict, total=False):
    slug: str
    created_at: datetime
    action: str
    actor: User | None
    is_op: bool
    description: str
    reason: str | None
    redact_slug: str | None
    post: Post | None
    target_user: User | None
    comment: Comment | None
    conversation_slug: str | None


def make_user(**values: Unpack[UserFields]) -> User:
    """Return SomeOne, who isn't `make_viewer`'s default viewer."""
    defaults: UserFields = {
        "id": 3,
        "username": "SomeOne",
        "created_at": datetime(2026, 10, 15, 1, 2, tzinfo=UTC),
        "is_admin": False,
        "invites_available": 2,
    }
    return User(**(defaults | values))


def make_post(**values: Unpack[PostFields]) -> Post:
    """
    Return a post in ~anime by SomeOne.

    `group_id`, `user_id` and `removed_by_id` come from `group`, `user` and `removed_by` unless
    given.
    """
    group = values.get("group") or Group(id=1, path="anime", short_description="Japanese animation")
    user = values.get("user") or make_user()
    removed_by = values.get("removed_by")
    defaults: PostFields = {
        "id": 1,
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "tags": [],
        "comment_count": 0,
        "vote_count": 0,
        "voting_closed": False,
        "created_at": datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
        "removed_by": None,
        "removed_by_id": removed_by.id if removed_by else None,
        "group": group,
        "group_id": group.id,
        "user": user,
        "user_id": user.id,
    }
    return Post(**(defaults | values))


def make_comment(**values: Unpack[CommentFields]) -> Comment:
    """
    Return a top-level comment by SomeOne on `make_post`'s post.

    `post_id`, `user_id` and `removed_by_id` come from `post`, `user` and `removed_by` unless
    given.
    """
    post = values.get("post") or make_post()
    user = values.get("user") or make_user()
    removed_by = values.get("removed_by")
    defaults: CommentFields = {
        "id": 5,
        "slug": "cmt123",
        "depth": 0,
        "text": "Great news",
        "tags": [],
        "vote_count": 0,
        "voting_closed": False,
        "created_at": datetime(2026, 10, 19, 12, 0, tzinfo=UTC),
        "removed_by": None,
        "removed_by_id": removed_by.id if removed_by else None,
        "post": post,
        "post_id": post.id,
        "user": user,
        "user_id": user.id,
    }
    return Comment(**(defaults | values))


def make_thread(
    *comments: Comment,
    text_html: str | None = None,
    hidden: Collection[int] = (),
    edits: Mapping[int, list[CommentEdit]] | None = None,
) -> Thread:
    """
    Return `comments` as a thread, on a post with `text_html` as its text.

    A comment shows its `text_html`, or its text in a paragraph if it has none. Comments with an id
    in `hidden` show neither. `edits` is keyed by comment id. The thread's count leaves out deleted
    and removed comments.
    """
    html = {
        c.id: None if c.id in hidden else c.text_html or f"<p>{c.text or ''}</p>" for c in comments
    }
    live = [c for c in comments if c.deleted_at is None and c.removed_at is None]
    tokens = flatten_tree(build_tree(list(comments), html, edits))
    return Thread(text_html, tokens, len(live))


def make_listed_tag(**values: Unpack[ListedTagFields]) -> ListedTag:
    """Return the listed tag `ask`. It has no color and anyone can add it."""
    defaults: ListedTagFields = {
        "id": 1,
        "slug": "ab12",
        "path": "ask",
        "description": None,
        "hue": None,
        "any_subtag": False,
        "mod_only": False,
        "retired_at": None,
    }
    return ListedTag(**(defaults | values))


def make_log_entry(**values: Unpack[LogEntryFields]) -> LogEntry:
    """Return a log line for a tag edit by Helper."""
    defaults: LogEntryFields = {
        "slug": "ent111",
        "created_at": datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
        "action": "post_tags_edited",
        "actor": make_user(id=8, username="Helper"),
        "is_op": False,
        "description": "added tag 'spoilers'",
        "reason": None,
        "redact_slug": "ent111",
        "post": None,
        "target_user": None,
    }
    return LogEntry(**(defaults | values))


def make_viewer(
    *grants: Grant,
    id: int = 7,
    username: str = "MyUser",
    is_admin: bool = False,
    banned: bool = False,
    preferences: Preferences = _DEFAULT_PREFERENCES,
) -> Viewer:
    """Return a logged-in MyUser with `grants`. `banned` gives them a permanent ban."""
    return Viewer(
        id=id,
        username=username,
        is_admin=is_admin,
        grants=frozenset(grants),
        ban=ViewerBan(id=1, expires_at=None) if banned else None,
        preferences=preferences,
    )
