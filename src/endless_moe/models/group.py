import re

from sqlalchemy import CheckConstraint, String, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base, IdMixin, TimestampMixin

GROUP_PATH_MAX_LENGTH = 64
GROUP_DESCRIPTION_MAX_LENGTH = 200

# dot-separated segments of lowercase letters and digits, single underscores inside. Every
# segment is a valid ltree label, so the column can become ltree with a plain cast and no
# value changes.
# Shared by validate_group_path and the CHECK constraint so the two can't drift. Changing it
# needs a hand-written migration recreating path_shape; autogenerate and `alembic check`
# don't compare CHECK bodies.
_SEGMENT = "[a-z0-9]+(_[a-z0-9]+)*"
GROUP_PATH_PATTERN = rf"{_SEGMENT}(\.{_SEGMENT})*"
# \A and \Z, not ^ and $: Python's $ matches before a trailing newline
_GROUP_PATH_RE = re.compile(rf"\A{GROUP_PATH_PATTERN}\Z")


def validate_group_path(value: str) -> None:
    """Raise `ValueError` if `value` is not a legal group path. Checks only; no lowercasing."""
    if len(value) > GROUP_PATH_MAX_LENGTH or not _GROUP_PATH_RE.match(value):
        raise ValueError(
            f"Group paths must be at most {GROUP_PATH_MAX_LENGTH} characters: lowercase "
            "letters and digits, single underscores inside a part, parts separated by dots."
        )


class Group(IdMixin, TimestampMixin, Base):
    __tablename__ = "groups"

    # the public identifier, shown as ~path; no slug
    path: Mapped[str] = mapped_column(String(GROUP_PATH_MAX_LENGTH), unique=True)
    short_description: Mapped[str | None] = mapped_column(String(GROUP_DESCRIPTION_MAX_LENGTH))

    __table_args__ = (
        CheckConstraint(text(rf"path ~ '\A{GROUP_PATH_PATTERN}\Z'"), name="path_shape"),
    )
