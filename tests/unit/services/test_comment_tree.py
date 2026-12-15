from datetime import UTC, datetime, timedelta

from endless_moe.models import Comment, CommentEdit
from endless_moe.services.comment_tree import (
    MAX_NESTING_DEPTH,
    CommentNode,
    TreeToken,
    build_tree,
    flatten_tree,
    prune_hidden,
    visit_marks,
)


def _chain(length: int) -> list[CommentNode]:
    # comment n replies to comment n - 1
    comments = [Comment(id=n, parent_id=n - 1 if n else None, slug=f"c{n}") for n in range(length)]
    return build_tree(comments, {n: "" for n in range(length)})


def _starts(tokens: list[TreeToken]) -> list[TreeToken]:
    return [t for t in tokens if t.kind == "comment_start"]


def _slug(token: TreeToken) -> str:
    assert token.node is not None
    return token.node.comment.slug


def test_build_tree_nests_and_orders() -> None:
    a = Comment(id=1, parent_id=None, slug="a")
    a1 = Comment(id=2, parent_id=1, slug="a1")
    b = Comment(id=3, parent_id=None, slug="b")
    a2 = Comment(id=4, parent_id=1, slug="a2")

    roots = build_tree([a, a1, b, a2], {1: "", 2: "", 3: "", 4: ""})

    assert [n.comment for n in roots] == [a, b]
    assert [n.comment for n in roots[0].replies] == [a1, a2]
    assert roots[1].replies == []
    assert [n.depth for n in roots] == [0, 0]
    assert [n.depth for n in roots[0].replies] == [1, 1]
    assert roots[0].parent is None
    assert all(n.parent is roots[0] for n in roots[0].replies)


def test_build_tree_child_before_parent() -> None:
    parent = Comment(id=1, parent_id=None, slug="parent")
    child = Comment(id=2, parent_id=1, slug="child")

    roots = build_tree([child, parent], {1: "", 2: ""})

    assert [n.comment for n in roots] == [parent]
    assert [n.comment for n in roots[0].replies] == [child]
    assert roots[0].replies[0].depth == 1


def test_build_tree_grandchild_first() -> None:
    parent = Comment(id=1, parent_id=None, slug="parent")
    child = Comment(id=2, parent_id=1, slug="child")
    grandchild = Comment(id=3, parent_id=2, slug="grandchild")

    roots = build_tree([grandchild, child, parent], {1: "", 2: "", 3: ""})

    assert [n.comment for n in roots] == [parent]
    assert [n.comment for n in roots[0].replies[0].replies] == [grandchild]
    assert roots[0].replies[0].replies[0].depth == 2


def test_build_tree_empty() -> None:
    assert build_tree([], {}) == []


def test_flatten_empty() -> None:
    assert flatten_tree([]) == []


def test_build_tree_text_html() -> None:
    comments = [
        Comment(id=1, parent_id=None, slug="a"),
        Comment(id=2, parent_id=1, slug="b"),
    ]

    roots = build_tree(comments, {1: "<p>one</p>", 2: "<p>two</p>"})

    assert roots[0].text_html == "<p>one</p>"
    assert roots[0].replies[0].text_html == "<p>two</p>"


def test_flatten_simple_tree() -> None:
    comments = [
        Comment(id=1, parent_id=None, slug="a"),
        Comment(id=2, parent_id=1, slug="a1"),
        Comment(id=3, parent_id=None, slug="b"),
    ]

    tokens = flatten_tree(build_tree(comments, {1: "", 2: "", 3: ""}))

    assert [t.kind for t in tokens] == [
        "comment_start",
        "replies_start",
        "comment_start",
        "comment_end",
        "replies_end",
        "comment_end",
        "comment_start",
        "comment_end",
    ]
    assert [(_slug(t), t.depth) for t in _starts(tokens)] == [("a", 0), ("a1", 1), ("b", 0)]


def test_flatten_reply_counts() -> None:
    comments = [
        Comment(id=1, parent_id=None, slug="a"),
        Comment(id=2, parent_id=1, slug="a1"),
        Comment(id=3, parent_id=1, slug="a2"),
        Comment(id=4, parent_id=None, slug="b"),
    ]

    tokens = flatten_tree(build_tree(comments, {1: "", 2: "", 3: "", 4: ""}))

    assert [(_slug(t), t.replies) for t in _starts(tokens)] == [
        ("a", 2),
        ("a1", 0),
        ("a2", 0),
        ("b", 0),
    ]


def test_flatten_cap_boundary() -> None:
    roots = _chain(MAX_NESTING_DEPTH + 3)

    tokens = flatten_tree(roots)

    starts = _starts(tokens)
    assert len(starts) == MAX_NESTING_DEPTH + 3
    for depth, token in enumerate(starts[: MAX_NESTING_DEPTH + 1]):
        assert token.depth == depth
        assert token.reply_to is None
    assert starts[MAX_NESTING_DEPTH - 1].replies == 1
    assert starts[MAX_NESTING_DEPTH].replies == 0
    for token in starts[MAX_NESTING_DEPTH + 1 :]:
        assert token.node is not None
        assert token.depth == MAX_NESTING_DEPTH
        assert token.replies == 0
        assert token.reply_to is token.node.parent
        assert token.reply_to is not None
    assert [t.kind for t in tokens].count("replies_start") == MAX_NESTING_DEPTH


def test_flatten_cap_small() -> None:
    # r > a > b, which has replies c (with reply d) and e, all past max_depth=2
    comments = [
        Comment(id=1, parent_id=None, slug="r"),
        Comment(id=2, parent_id=1, slug="a"),
        Comment(id=3, parent_id=2, slug="b"),
        Comment(id=4, parent_id=3, slug="c"),
        Comment(id=5, parent_id=4, slug="d"),
        Comment(id=6, parent_id=3, slug="e"),
    ]

    tokens = flatten_tree(build_tree(comments, {n: "" for n in range(1, 7)}), max_depth=2)

    assert [
        (_slug(t), t.depth, t.replies, t.reply_to and t.reply_to.comment.slug)
        for t in _starts(tokens)
    ] == [
        ("r", 0, 1, None),
        ("a", 1, 1, None),
        ("b", 2, 0, None),
        ("c", 2, 0, "b"),
        ("d", 2, 0, "c"),
        ("e", 2, 0, "b"),
    ]
    # c, d and e close before a's replies do: they render as siblings of b
    assert [_slug(t) if t.kind == "comment_start" else t.kind for t in tokens] == [
        "r",
        "replies_start",
        "a",
        "replies_start",
        "b",
        "comment_end",
        "c",
        "comment_end",
        "d",
        "comment_end",
        "e",
        "comment_end",
        "replies_end",
        "comment_end",
        "replies_end",
        "comment_end",
    ]


def test_flatten_descendant_counts() -> None:
    # a > a1 > a1x, a > a2; b alone
    comments = [
        Comment(id=1, parent_id=None, slug="a"),
        Comment(id=2, parent_id=1, slug="a1"),
        Comment(id=3, parent_id=2, slug="a1x"),
        Comment(id=4, parent_id=1, slug="a2"),
        Comment(id=5, parent_id=None, slug="b"),
    ]

    tokens = flatten_tree(build_tree(comments, {n: "" for n in range(1, 6)}))

    assert [(_slug(t), t.descendants) for t in _starts(tokens)] == [
        ("a", 3),
        ("a1", 1),
        ("a1x", 0),
        ("a2", 0),
        ("b", 0),
    ]


def test_flatten_descendants_at_cap() -> None:
    # r > a > b, which has replies c (with reply d) and e; b's descendants render flat
    comments = [
        Comment(id=1, parent_id=None, slug="r"),
        Comment(id=2, parent_id=1, slug="a"),
        Comment(id=3, parent_id=2, slug="b"),
        Comment(id=4, parent_id=3, slug="c"),
        Comment(id=5, parent_id=4, slug="d"),
        Comment(id=6, parent_id=3, slug="e"),
    ]

    tokens = flatten_tree(build_tree(comments, {n: "" for n in range(1, 7)}), max_depth=2)

    assert [(_slug(t), t.descendants) for t in _starts(tokens)] == [
        ("r", 5),
        ("a", 4),
        ("b", 0),
        ("c", 0),
        ("d", 0),
        ("e", 0),
    ]


def test_flatten_replies_start_depth() -> None:
    tokens = flatten_tree(_chain(3))

    assert [t.depth for t in tokens if t.kind == "replies_start"] == [1, 2]


def test_deep_chain_2000() -> None:
    roots = _chain(2000)

    tokens = flatten_tree(roots)

    open_replies = deepest = 0
    for token in tokens:
        if token.kind == "replies_start":
            open_replies += 1
            deepest = max(deepest, open_replies)
        elif token.kind == "replies_end":
            open_replies -= 1
    assert open_replies == 0
    assert deepest == MAX_NESTING_DEPTH
    assert len(_starts(tokens)) == 2000
    node = roots[0]
    while node.replies:
        node = node.replies[0]
    assert node.depth == 1999


def _tree(text_html: dict[int, str | None], parents: dict[int, int | None]) -> list[CommentNode]:
    comments = [Comment(id=n, parent_id=parents[n], slug=f"c{n}") for n in text_html]
    return build_tree(comments, text_html)


def test_prune_hidden_keeps_placeholder_with_visible_reply() -> None:
    roots = _tree({1: None, 2: "<p>reply</p>"}, {1: None, 2: 1})

    pruned = prune_hidden(roots)

    assert pruned == roots
    assert [n.comment.id for n in pruned[0].replies] == [2]


def test_prune_hidden_drops_hidden_leaf() -> None:
    roots = _tree({1: "<p>a</p>", 2: None, 3: None}, {1: None, 2: 1, 3: None})

    pruned = prune_hidden(roots)

    assert [n.comment.id for n in pruned] == [1]
    assert pruned[0].replies == []


def test_prune_hidden_keeps_listed_hidden_leaf() -> None:
    roots = _tree({1: None, 2: None, 3: None}, {1: None, 2: 1, 3: None})

    pruned = prune_hidden(roots, {2})

    assert [n.comment.id for n in pruned] == [1]
    assert [n.comment.id for n in pruned[0].replies] == [2]


def test_prune_hidden_drops_hidden_chain() -> None:
    roots = _tree({1: None, 2: None, 3: None}, {1: None, 2: 1, 3: 2})

    assert prune_hidden(roots) == []


def test_prune_hidden_keeps_order() -> None:
    text_html: dict[int, str | None] = {1: "a", 2: None, 3: "c", 4: None, 5: "e", 6: "f"}
    parents: dict[int, int | None] = {1: None, 2: None, 3: None, 4: 3, 5: 3, 6: 4}
    roots = _tree(text_html, parents)

    pruned = prune_hidden(roots)

    assert [n.comment.id for n in pruned] == [1, 3]
    assert [n.comment.id for n in pruned[1].replies] == [4, 5]
    assert [n.comment.id for n in pruned[1].replies[0].replies] == [6]


def test_prune_hidden_deep_chain() -> None:
    length = 5000
    text_html: dict[int, str | None] = {n: None for n in range(length)}
    text_html[length - 1] = "<p>last</p>"
    roots = _tree(text_html, {n: n - 1 if n else None for n in range(length)})

    assert prune_hidden(roots) == roots
    text_html[length - 1] = None
    assert prune_hidden(_tree(text_html, {n: n - 1 if n else None for n in range(length)})) == []


def test_build_tree_edits() -> None:
    a = Comment(id=1, parent_id=None, slug="a")
    a1 = Comment(id=2, parent_id=1, slug="a1")
    edits = [CommentEdit(id=5, comment_id=1), CommentEdit(id=4, comment_id=1)]

    roots = build_tree([a, a1], {1: "", 2: ""}, {1: edits})

    assert roots[0].edits == edits
    assert roots[0].replies[0].edits == []


def test_build_tree_no_edits() -> None:
    roots = _chain(2)

    assert roots[0].edits == []
    assert roots[0].replies[0].edits == []


# the viewer's previous visit
T0 = datetime(2026, 12, 1, tzinfo=UTC)
OLD = T0 - timedelta(days=1)
NEW = T0 + timedelta(hours=1)
VIEWER_ID = 7
OTHER_ID = 8


def _visit_tree(spec: list[tuple[int, int | None, datetime]]) -> list[CommentNode]:
    """Build a tree from (id, parent id, created_at), all by OTHER_ID and visible."""
    comments = [
        Comment(id=i, parent_id=p, slug=f"c{i}", user_id=OTHER_ID, created_at=at)
        for i, p, at in spec
    ]
    return build_tree(comments, {i: "" for i, _, _ in spec})


def _marks(roots: list[CommentNode], collapse: bool = True) -> tuple[set[int], set[int]]:
    return visit_marks(roots, since=T0, viewer_id=VIEWER_ID, collapse=collapse)


# r1 (1) > a (2, old) > b (3, new); r2 (4) > c (5); r3 (6)
_FIRST_TREE = [
    (1, None, OLD),
    (2, 1, OLD),
    (3, 2, NEW),
    (4, None, OLD),
    (5, 4, OLD),
    (6, None, OLD),
]


def test_visit_marks_new_and_ancestors_open() -> None:
    assert _marks(_visit_tree(_FIRST_TREE)) == ({3}, {4, 6})


def test_visit_marks_sibling_of_open_collapses() -> None:
    # r (1) > a (2) > b (3, new); r > d (4) > e (5)
    roots = _visit_tree([(1, None, OLD), (2, 1, OLD), (3, 2, NEW), (4, 1, OLD), (5, 4, OLD)])

    assert _marks(roots) == ({3}, {4})


def test_visit_marks_nothing_new() -> None:
    roots = _visit_tree([(1, None, OLD), (2, 1, OLD), (3, None, OLD)])

    assert _marks(roots) == (set(), set())


def test_visit_marks_own_comment_not_new() -> None:
    roots = _visit_tree([(1, None, OLD), (2, 1, NEW), (3, None, OLD)])
    roots[0].replies[0].comment.user_id = VIEWER_ID

    assert _marks(roots) == (set(), set())


def test_visit_marks_removed_placeholder() -> None:
    a = Comment(id=1, parent_id=None, slug="a", user_id=OTHER_ID, created_at=OLD, removed_at=NEW)
    b = Comment(id=2, parent_id=1, slug="b", user_id=OTHER_ID, created_at=NEW)
    c = Comment(id=3, parent_id=None, slug="c", user_id=OTHER_ID, created_at=OLD)
    roots = build_tree([a, b, c], {1: None, 2: "", 3: ""})

    # a stays open as b's ancestor; c, top-level and outside it, collapses
    assert _marks(roots) == ({2}, {3})


def test_visit_marks_deleted_new_not_new() -> None:
    c = Comment(id=1, parent_id=None, slug="c", user_id=OTHER_ID, created_at=NEW, deleted_at=NEW)
    d = Comment(id=2, parent_id=1, slug="d", user_id=OTHER_ID, created_at=NEW)
    e = Comment(id=3, parent_id=None, slug="e", user_id=OTHER_ID, created_at=OLD)
    roots = build_tree([c, d, e], {1: None, 2: "", 3: ""})

    assert _marks(roots) == ({2}, {3})


def test_visit_marks_collapse_off() -> None:
    assert _marks(_visit_tree(_FIRST_TREE), collapse=False) == ({3}, set())


def test_visit_marks_deep_chain() -> None:
    length = 2000
    roots = _visit_tree(
        [(n, n - 1 if n else None, NEW if n == length - 1 else OLD) for n in range(length)]
    )

    assert _marks(roots) == ({length - 1}, set())


def test_flatten_marks_tokens() -> None:
    roots = _visit_tree([(1, None, OLD), (2, 1, NEW), (3, None, OLD), (4, 3, OLD)])

    starts = _starts(flatten_tree(roots, new={2}, collapsed={3}))

    flags = {t.node.comment.id: (t.new, t.collapsed) for t in starts if t.node is not None}
    assert flags == {1: (False, False), 2: (True, False), 3: (False, True), 4: (False, False)}
