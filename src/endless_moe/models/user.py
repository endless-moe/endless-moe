import re
import unicodedata
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, String, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, USERNAME_PATTERN
from endless_moe.models.base import Base, IdMixin, SlugMixin, TimestampMixin

# \A and \Z, not ^ and $: Python's $ matches before a trailing newline
_USERNAME_RE = re.compile(rf"\A{USERNAME_PATTERN}\Z")

# a constant so callers can tell a taken username from other integrity errors
USERNAME_UNIQUE_INDEX = "uq_users_lower_username"

EMAIL_NOTE_MAX_LENGTH = 100


def validate_username(value: str) -> None:
    """Check the format of an already trimmed username. It may still be taken."""
    if not _USERNAME_RE.match(value):
        raise ValueError(
            f"Usernames must be {USERNAME_MIN_LENGTH}-{USERNAME_MAX_LENGTH} characters of "
            "letters, digits, hyphens, and underscores, starting and ending with a letter "
            "or digit."
        )


def validate_email_note(value: str) -> str | None:
    """Trim and check an email note. None if it's blank."""
    value = value.strip()
    if len(value) > EMAIL_NOTE_MAX_LENGTH:
        raise ValueError(f"Notes may be at most {EMAIL_NOTE_MAX_LENGTH} characters.")
    # Postgres rejects NUL. without this check, saving would fail after the confirm link is used up
    if any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("Notes may not contain control characters.")
    return value or None


class User(IdMixin, SlugMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # short because users are known by their username
    slug_length = 5

    # keeps the case it was entered in but is unique ignoring case. NULL once deleted
    username: Mapped[str | None] = mapped_column(String(USERNAME_MAX_LENGTH))

    # no length limit so it still fits if the hashing parameters change. deferred so it can't leak
    # through a repr or traceback. NULL once deleted
    password_hash: Mapped[str | None] = mapped_column(String, deferred=True)

    # the normalized recovery email, only ever stored as a hash. deferred so it can't leak through a
    # repr or traceback. NULL if not set or once deleted
    email_hash: Mapped[str | None] = mapped_column(String, deferred=True)
    # the user's own reminder of which address it is. only shown to them
    email_note: Mapped[str | None] = mapped_column(String(EMAIL_NOTE_MAX_LENGTH))

    # only the CLI can make someone an admin
    is_admin: Mapped[bool] = mapped_column(server_default=false())
    # how many more people can register with this user's invite codes. ignored for admins
    invites_available: Mapped[int] = mapped_column(server_default="0")
    # never cleared. not SoftDeleteMixin because users aren't purged
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(text(rf"username ~ '\A{USERNAME_PATTERN}\Z'"), name="username_shape"),
        Index(USERNAME_UNIQUE_INDEX, func.lower(username), unique=True),
        CheckConstraint(text("invites_available >= 0"), name="invites_available_not_negative"),
        CheckConstraint(
            text(
                "(username IS NULL) = (deleted_at IS NOT NULL)"
                " AND (password_hash IS NULL) = (deleted_at IS NOT NULL)"
                " AND (deleted_at IS NULL OR (email_hash IS NULL AND email_note IS NULL))"
            ),
            name="deleted_identity",
        ),
    )
