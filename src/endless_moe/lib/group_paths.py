"""The group path format, and nesting paths for display."""

from collections.abc import Iterable
from dataclasses import dataclass, field

GROUP_PATH_MAX_LENGTH = 64

# dot-separated segments of lowercase letters and digits with single underscores inside. every
# segment is a valid ltree label, so the column can become ltree with a plain cast.
# validate_group_path, the CHECK constraint and Markdown `~group` links all use this. changing it
# needs a hand-written migration that recreates path_shape because autogenerate and `alembic check`
# don't compare CHECK bodies
_SEGMENT = "[a-z0-9]+(_[a-z0-9]+)*"
GROUP_PATH_PATTERN = rf"{_SEGMENT}(\.{_SEGMENT})*"


@dataclass
class GroupPathNode:
    path: str
    children: list[GroupPathNode] = field(default_factory=list)


def nest_group_paths(paths: Iterable[str]) -> list[GroupPathNode]:
    """
    Nest paths under their parents and return the top level.

    A path whose parent is missing goes under its nearest ancestor in `paths`. Without one it's at
    the top level.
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
