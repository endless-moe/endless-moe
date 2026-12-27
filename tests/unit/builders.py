"""Builders for test data: valid objects by default, with any listed field overridden."""

from datetime import UTC, datetime
from typing import TypedDict, Unpack

from endless_moe.models import Comment, Group, Post, User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan

_DEFAULT_PREFERENCES = Preferences()


class UserFields(TypedDict, total=False):
    id: int
    slug: str
    username: str | None
    created_at: datetime
    is_admin: bool
    invites_available: int


class PostFields(TypedDict, total=False):
    id: int
    slug: str
    title: str | None
    link: str | None
    tags: list[str]
    comment_count: int
    created_at: datetime
    deleted_at: datetime | None
    admin_deleted: bool
    removed_at: datetime | None
    group: Group
    user: User
    user_id: int


class CommentFields(TypedDict, total=False):
    id: int
    slug: str
    depth: int
    text: str | None
    tags: list[str]
    created_at: datetime
    deleted_at: datetime | None
    admin_deleted: bool
    removed_at: datetime | None
    removed_by: User | None
    removal_reason: str | None
    post: Post
    post_id: int
    user: User
    user_id: int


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
    """Return a post in ~anime by SomeOne; `user_id` follows `user` unless given."""
    user = values.get("user") or make_user()
    defaults: PostFields = {
        "id": 1,
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "tags": [],
        "comment_count": 0,
        "created_at": datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
        "group": Group(id=1, path="anime", short_description="Japanese animation"),
        "user": user,
        "user_id": user.id,
    }
    return Post(**(defaults | values))


def make_comment(**values: Unpack[CommentFields]) -> Comment:
    """
    Return a top-level comment by SomeOne on `make_post`'s post; `post_id` and `user_id` follow
    `post` and `user` unless given.
    """
    post = values.get("post") or make_post()
    user = values.get("user") or make_user()
    defaults: CommentFields = {
        "id": 5,
        "slug": "cmt123",
        "depth": 0,
        "text": "Great news",
        "tags": [],
        "created_at": datetime(2026, 10, 19, 12, 0, tzinfo=UTC),
        "removed_by": None,
        "post": post,
        "post_id": post.id,
        "user": user,
        "user_id": user.id,
    }
    return Comment(**(defaults | values))


def make_viewer(
    *grants: Grant,
    id: int = 7,
    username: str = "MyUser",
    is_admin: bool = False,
    banned: bool = False,
    preferences: Preferences = _DEFAULT_PREFERENCES,
) -> Viewer:
    """Return a logged-in MyUser holding `grants`; `banned` gives a permanent ban."""
    return Viewer(
        id=id,
        username=username,
        is_admin=is_admin,
        grants=frozenset(grants),
        ban=ViewerBan(id=1, expires_at=None) if banned else None,
        preferences=preferences,
    )
