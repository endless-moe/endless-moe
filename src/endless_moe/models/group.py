import re

from sqlalchemy import CheckConstraint, String, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.lib.group_paths import GROUP_PATH_MAX_LENGTH, GROUP_PATH_PATTERN
from endless_moe.models.base import Base, IdMixin, TimestampMixin
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer

GROUP_DESCRIPTION_MAX_LENGTH = 200

# \A and \Z, not ^ and $: Python's $ matches before a trailing newline
_GROUP_PATH_RE = re.compile(rf"\A{GROUP_PATH_PATTERN}\Z")


def validate_group_path(value: str) -> None:
    """Check a group path that's already lowercase."""
    if len(value) > GROUP_PATH_MAX_LENGTH or not _GROUP_PATH_RE.match(value):
        raise ValueError(
            f"Group paths must be at most {GROUP_PATH_MAX_LENGTH} characters: lowercase "
            "letters and digits, single underscores inside a part, parts separated by dots."
        )


class Group(IdMixin, TimestampMixin, Base):
    __tablename__ = "groups"

    # the public identifier, shown as ~path
    path: Mapped[str] = mapped_column(String(GROUP_PATH_MAX_LENGTH), unique=True)
    short_description: Mapped[str | None] = mapped_column(String(GROUP_DESCRIPTION_MAX_LENGTH))
    # only admins and holders of `Grant.POST_RESTRICTED` can post. anyone can still comment.
    # subgroups aren't affected
    restricted: Mapped[bool] = mapped_column(server_default=text("false"))

    __table_args__ = (
        CheckConstraint(text(rf"path ~ '\A{GROUP_PATH_PATTERN}\Z'"), name="path_shape"),
    )

    def may_post(self, viewer: Viewer) -> bool:
        if viewer.banned:
            return False
        return not self.restricted or viewer.may(Grant.POST_RESTRICTED)
