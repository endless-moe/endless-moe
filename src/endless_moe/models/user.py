import re
import unicodedata
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, Index, String, false, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, USERNAME_PATTERN
from endless_moe.models.base import Base, IdMixin, SlugMixin, TimestampMixin
from endless_moe.models.user_grant import Grant, UserGrant

if TYPE_CHECKING:
    # ban.py imports this module, so the relationship names `Ban` by string
    from endless_moe.models.ban import Ban

# \A and \Z, not ^ and $: Python's $ matches before a trailing newline
_USERNAME_RE = re.compile(rf"\A{USERNAME_PATTERN}\Z")

# named explicitly so callers can tell a taken username apart from other integrity errors
USERNAME_UNIQUE_INDEX = "uq_users_lower_username"

EMAIL_NOTE_MAX_LENGTH = 100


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


def validate_email_note(value: str) -> str | None:
    """
    Return `value` stripped, or `None` if that leaves it empty.

    Raises `ValueError` if it's longer than `EMAIL_NOTE_MAX_LENGTH` or holds a control or
    format character; Postgres rejects NUL, which would fail the commit at confirm time,
    after the link is used up.
    """
    value = value.strip()
    if len(value) > EMAIL_NOTE_MAX_LENGTH:
        raise ValueError(f"Notes may be at most {EMAIL_NOTE_MAX_LENGTH} characters.")
    if any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("Notes may not contain control characters.")
    return value or None


class User(IdMixin, SlugMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # username, not slug, is the public handle, so a small space is fine
    slug_length = 5

    # stored as entered; uniqueness is case-insensitive, display is not. NULL once deleted.
    username: Mapped[str | None] = mapped_column(String(USERNAME_MAX_LENGTH))

    # string from lib.hashing; unbounded so parameter changes still fit. Deferred so it
    # never loads unasked and can't leak through a repr or traceback. NULL once deleted.
    password_hash: Mapped[str | None] = mapped_column(String, deferred=True)

    # recovery email, normalized (lib.emails) then hashed (lib.hashing); never stored as
    # plaintext. Deferred as `password_hash` is. NULL when unset and once deleted.
    email_hash: Mapped[str | None] = mapped_column(String, deferred=True)
    # the owner's reminder of which address `email_hash` is; shown only to them
    email_note: Mapped[str | None] = mapped_column(String(EMAIL_NOTE_MAX_LENGTH))

    # set only by the CLI (endless_moe.cli)
    is_admin: Mapped[bool] = mapped_column(server_default=false())
    # registrations this user's invite codes may still admit; ignored for admins
    invites_available: Mapped[int] = mapped_column(server_default="0")
    # account deletion; set once, never cleared. Users aren't purged, so no SoftDeleteMixin.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # loaded only where asked (`with_grants=True` in data.users); written through
    # data.user_grants, so view-only
    grant_rows: Mapped[list[UserGrant]] = relationship(
        lazy="raise", foreign_keys="UserGrant.user_id", viewonly=True
    )
    # the unlifted ban row, possibly expired; loaded wherever `grant_rows` is. Written through
    # data.bans, so view-only.
    open_ban: Mapped[Ban | None] = relationship(
        "Ban",
        lazy="raise",
        viewonly=True,
        uselist=False,
        primaryjoin="and_(Ban.user_id == User.id, Ban.lifted_at.is_(None))",
    )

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

    @property
    def grants(self) -> frozenset[str]:
        """The user's site-wide grant values; empty for a user built but never loaded."""
        return frozenset(row.grant for row in self.grant_rows if row.group_id is None)

    @property
    def active_ban(self) -> Ban | None:
        """`open_ban` if it hasn't expired, else `None`."""
        ban = self.open_ban
        if ban is not None and ban.active_at(datetime.now(UTC)):
            return ban
        return None

    @property
    def banned(self) -> bool:
        return self.active_ban is not None

    def may(self, grant: Grant) -> bool:
        """
        Return whether the user is an admin, holds `Grant.ALL`, or holds `grant`, and isn't
        banned. A ban refuses every grant, admins' included.
        """
        if self.banned:
            return False
        grants = self.grants
        return self.is_admin or Grant.ALL in grants or grant in grants
