from endless_moe.lib.group_paths import (
    GROUP_PATH_MAX_LENGTH,
    GROUP_PATH_PATTERN,
    GroupPathNode,
    nest_group_paths,
)


def test_pattern_unchanged() -> None:
    # the groups.path_shape CHECK has a copy of this pattern, so changing it needs a migration
    assert GROUP_PATH_PATTERN == r"[a-z0-9]+(_[a-z0-9]+)*(\.[a-z0-9]+(_[a-z0-9]+)*)*"
    assert GROUP_PATH_MAX_LENGTH == 64


def _outline(nodes: list[GroupPathNode]) -> list[object]:
    return [(node.path, _outline(node.children)) for node in nodes]


def test_nest_group_paths() -> None:
    # ~a.b and ~z don't exist. "a_c" sorts between "a" and "ab"
    paths = {"ab", "z.y", "a.b.c.d", "a_c", "a", "a.b.c"}

    assert _outline(nest_group_paths(paths)) == [
        ("a", [("a.b.c", [("a.b.c.d", [])])]),
        ("a_c", []),
        ("ab", []),
        ("z.y", []),
    ]


def test_nest_group_paths_empty() -> None:
    assert nest_group_paths([]) == []
