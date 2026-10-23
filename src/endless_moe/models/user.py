import re

from sqlalchemy import CheckConstraint, Index, String, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base, IdMixin, SlugMixin, TimestampMixin

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 25

# letters, digits, hyphen, underscore; alphanumeric at both ends so `-name` can't pass for
# `name`. Shared by validate_username and the CHECK constraint so the two can't drift.
# Changing this or the lengths needs a hand-written migration recreating username_shape;
# autogenerate and `alembic check` don't compare CHECK bodies, so the db keeps the old rule.
USERNAME_PATTERN = (
    f"[0-9A-Za-z][0-9A-Za-z_-]{{{USERNAME_MIN_LENGTH - 2},{USERNAME_MAX_LENGTH - 2}}}[0-9A-Za-z]"
)
# \A and \Z, not ^ and $: Python's $ matches before a trailing newline
_USERNAME_RE = re.compile(rf"\A{USERNAME_PATTERN}\Z")

# named explicitly so callers can tell a taken username apart from other integrity errors
USERNAME_UNIQUE_INDEX = "uq_users_lower_username"


def validate_username(value: str) -> None:
    """
    Raise `ValueError` if `value` is not a legal username.

    Checks only; trimming or other normalization belongs before this call,
    as does a uniqueness check.
    """
    if not _USERNAME_RE.match(value):
        raise ValueError(
            f"Usernames must be {USERNAME_MIN_LENGTH}-{USERNAME_MAX_LENGTH} characters of "
            "letters, digits, hyphens, and underscores, starting and ending with a letter "
            "or digit."
        )


class User(IdMixin, SlugMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # username, not slug, is the public handle, so a small space is fine
    slug_length = 5

    # stored as entered; uniqueness is case-insensitive, display is not
    username: Mapped[str] = mapped_column(String(USERNAME_MAX_LENGTH))

    # string from lib.hashing; unbounded so parameter changes still fit. Deferred so it
    # never loads unasked and can't leak through a repr or traceback.
    password_hash: Mapped[str] = mapped_column(String, deferred=True)

    # set only by the CLI (endless_moe.cli)
    is_admin: Mapped[bool] = mapped_column(server_default=false())
    # registrations this user's invite codes may still admit; ignored for admins
    invites_available: Mapped[int] = mapped_column(server_default="0")

    __table_args__ = (
        CheckConstraint(text(rf"username ~ '\A{USERNAME_PATTERN}\Z'"), name="username_shape"),
        Index(USERNAME_UNIQUE_INDEX, func.lower(username), unique=True),
        CheckConstraint(text("invites_available >= 0"), name="invites_available_not_negative"),
    )
