"""
Comment threads as trees, and the flat token list the post template renders them from.

The functions iterate with explicit stacks: a reply chain can be deeper than Python's
recursion limit.
"""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from endless_moe.models.comment import Comment
from endless_moe.models.comment_edit import CommentEdit

# deepest rendered nesting; deeper comments render flat at this depth with a "Reply to" link
MAX_NESTING_DEPTH = 100


# eq=False: nodes compare by identity; field comparison would walk the whole tree
@dataclass(eq=False)
class CommentNode:
    comment: Comment
    # None when the comment is hidden from the viewer: render the placeholder
    text_html: str | None
    # true depth; top-level is 0
    depth: int = 0
    # repr=False: parent and replies refer to each other
    parent: CommentNode | None = field(default=None, repr=False)
    replies: list[CommentNode] = field(default_factory=list, repr=False)
    # saved earlier versions, newest first; only filled in for admins
    edits: list[CommentEdit] = field(default_factory=list, repr=False)


def build_tree(
    comments: list[Comment],
    text_html: Mapping[int, str | None],
    edits: Mapping[int, list[CommentEdit]] | None = None,
) -> list[CommentNode]:
    """
    Return the top-level nodes of `comments`, each level in input order.

    `text_html` and `edits` are keyed by comment id; a comment missing from `edits` gets none.
    Every `parent_id` must be the id of a comment in `comments`. A reply listed before its
    parent still nests under it.
    """
    edits = edits or {}
    nodes = {c.id: CommentNode(c, text_html[c.id], edits=edits.get(c.id, [])) for c in comments}
    roots: list[CommentNode] = []
    for comment in comments:
        node = nodes[comment.id]
        if comment.parent_id is None:
            roots.append(node)
        else:
            node.parent = nodes[comment.parent_id]
            node.parent.replies.append(node)
    stack = list(roots)
    while stack:
        node = stack.pop()
        for reply in node.replies:
            reply.depth = node.depth + 1
        stack.extend(node.replies)
    return roots


def prune_hidden(
    roots: list[CommentNode], keep: AbstractSet[int] = frozenset()
) -> list[CommentNode]:
    """
    Remove every hidden node with no visible node below it, except those whose comment id is
    in `keep`; return the remaining roots.

    Hidden means `text_html is None`. Order is kept. Changes the nodes' `replies` in place.
    """
    # pre-order: every node comes before its descendants, so reversed, after them
    order: list[CommentNode] = []
    stack = list(roots)
    while stack:
        node = stack.pop()
        order.append(node)
        stack.extend(node.replies)
    kept: set[CommentNode] = set()
    for node in reversed(order):
        node.replies = [r for r in node.replies if r in kept]
        if node.text_html is not None or node.replies or node.comment.id in keep:
            kept.add(node)
    return [r for r in roots if r in kept]


@dataclass(frozen=True)
class TreeToken:
    kind: Literal["comment_start", "replies_start", "replies_end", "comment_end"]
    # set on comment_start only
    node: CommentNode | None = None
    # comment_start: rendered depth, min(true depth, max_depth)
    # replies_start: rendered depth of the comments the list holds
    depth: int = 0
    # the rest are set on comment_start only
    # replies rendered nested under this comment
    replies: int = 0
    # descendants rendered nested under this comment
    descendants: int = 0
    # the parent, for comments rendered flat past max_depth
    reply_to: CommentNode | None = None
    # posted since the viewer's last visit
    new: bool = False
    # renders closed
    collapsed: bool = False


_REPLIES_END = TreeToken("replies_end")
_COMMENT_END = TreeToken("comment_end")


def visit_marks(
    roots: list[CommentNode], *, since: datetime, viewer_id: int, collapse: bool
) -> tuple[set[int], set[int]]:
    """
    Return the ids of the comments under `roots` that are new since `since`, and of those to
    render collapsed.

    New: created after `since`, not by `viewer_id`, visible (`text_html` not None), and
    neither deleted nor removed. When `collapse` is true and something is new, the new
    comments and their ancestors stay open; every other comment that is top-level or
    replies to an open comment is collapsed. Otherwise nothing is collapsed.
    """
    nodes: list[CommentNode] = []
    stack = list(roots)
    while stack:
        node = stack.pop()
        nodes.append(node)
        stack.extend(node.replies)
    new_nodes = [
        n
        for n in nodes
        if n.text_html is not None
        and n.comment.deleted_at is None
        and n.comment.removed_at is None
        and n.comment.user_id != viewer_id
        and n.comment.created_at > since
    ]
    new = {n.comment.id for n in new_nodes}
    if not collapse or not new:
        return new, set()
    open_nodes: set[CommentNode] = set()
    for walk in new_nodes:
        current: CommentNode | None = walk
        # stops at the first node already open: its ancestors are open too
        while current is not None and current not in open_nodes:
            open_nodes.add(current)
            current = current.parent
    collapsed = {
        n.comment.id
        for n in nodes
        if n not in open_nodes and (n.parent is None or n.parent in open_nodes)
    }
    return new, collapsed


def flatten_tree(
    roots: list[CommentNode],
    max_depth: int = MAX_NESTING_DEPTH,
    *,
    new: AbstractSet[int] = frozenset(),
    collapsed: AbstractSet[int] = frozenset(),
) -> list[TreeToken]:
    """
    Return the tree under `roots` as pre-order tokens, for markup without template recursion.

    A comment above `max_depth` with replies wraps them in `replies_start` and `replies_end`
    between its `comment_start` and `comment_end`. A comment at `max_depth` renders without
    nested replies; its descendants follow it in pre-order at `max_depth`, each with
    `reply_to` set to its parent. A `comment_start` whose comment id is in `new` or
    `collapsed` has that flag set.
    """
    # pre-order: every node comes before its descendants, so reversed, after them
    order: list[CommentNode] = []
    stack_nodes = list(roots)
    while stack_nodes:
        node = stack_nodes.pop()
        order.append(node)
        stack_nodes.extend(node.replies)
    subtree_sizes: dict[CommentNode, int] = {}
    for node in reversed(order):
        subtree_sizes[node] = 1 + sum(subtree_sizes[r] for r in node.replies)

    tokens: list[TreeToken] = []
    stack: list[CommentNode | TreeToken] = list(reversed(roots))
    while stack:
        item = stack.pop()
        if isinstance(item, TreeToken):
            tokens.append(item)
        elif item.replies and item.depth < max_depth:
            tokens.append(
                TreeToken(
                    "comment_start",
                    item,
                    depth=item.depth,
                    replies=len(item.replies),
                    descendants=subtree_sizes[item] - 1,
                    new=item.comment.id in new,
                    collapsed=item.comment.id in collapsed,
                )
            )
            tokens.append(TreeToken("replies_start", depth=item.depth + 1))
            stack.extend((_COMMENT_END, _REPLIES_END, *reversed(item.replies)))
        else:
            tokens.append(
                TreeToken(
                    "comment_start",
                    item,
                    depth=min(item.depth, max_depth),
                    reply_to=item.parent if item.depth > max_depth else None,
                    new=item.comment.id in new,
                    collapsed=item.comment.id in collapsed,
                )
            )
            tokens.append(_COMMENT_END)
            stack.extend(reversed(item.replies))
    return tokens
