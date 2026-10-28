"""
SQLAlchemy models.

Every model module must be imported here, or Alembic autogenerate won't see its tables.
"""

from endless_moe.models.base import Base, IdMixin, SlugMixin, TimestampMixin
from endless_moe.models.comment import Comment
from endless_moe.models.group import Group
from endless_moe.models.invite_code import InviteCode
from endless_moe.models.post import Post
from endless_moe.models.user import User

__all__ = [
    "Base",
    "Comment",
    "Group",
    "IdMixin",
    "InviteCode",
    "Post",
    "SlugMixin",
    "TimestampMixin",
    "User",
]
