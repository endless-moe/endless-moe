"""
Group path shape, shared by `models.group` and the Markdown `~group` links, and nesting paths
for display.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

GROUP_PATH_MAX_LENGTH = 64

# dot-separated segments of lowercase letters and digits, single underscores inside. Every
# segment is a valid ltree label, so the column can become ltree with a plain cast and no
# value changes.
# Shared by validate_group_path, the CHECK constraint and the Markdown `~group` rule so they
# can't drift. Changing it needs a hand-written migration recreating path_shape; autogenerate
# and `alembic check` don't compare CHECK bodies.
_SEGMENT = "[a-z0-9]+(_[a-z0-9]+)*"
GROUP_PATH_PATTERN = rf"{_SEGMENT}(\.{_SEGMENT})*"


@dataclass
class GroupPathNode:
    """A group path and the paths nested under it."""

    path: str
    children: list[GroupPathNode] = field(default_factory=list)


def nest_group_paths(paths: Iterable[str]) -> list[GroupPathNode]:
    """
    Nest `paths` and return the top level. A path whose parent isn't in `paths` goes under its
    nearest ancestor that is, else at the top level.
    """
    roots: list[GroupPathNode] = []
    # the last path added and its ancestors, outermost first
    branch: list[GroupPathNode] = []
    # by segments, so a group's subgroups directly follow it
    for path in sorted(paths, key=lambda path: path.split(".")):
        while branch and not path.startswith(f"{branch[-1].path}."):
            branch.pop()
        node = GroupPathNode(path)
        (branch[-1].children if branch else roots).append(node)
        branch.append(node)
    return roots
