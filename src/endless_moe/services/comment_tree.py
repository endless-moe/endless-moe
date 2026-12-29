"""
Comment trees and the flat list of tokens the post template renders them from.

These functions use stacks instead of recursion because a reply chain can be deeper than Python's
recursion limit.
"""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from endless_moe.models.comment import Comment
from endless_moe.models.comment_edit import CommentEdit

# deeper comments render flat at this depth with a "Reply to" link
MAX_NESTING_DEPTH = 100


# eq=False because comparing fields would walk the whole tree
@dataclass(eq=False)
class CommentNode:
    comment: Comment
    # None if hidden from the viewer. a placeholder is rendered instead
    text_html: str | None
    # 0 for top-level comments. can be more than MAX_NESTING_DEPTH
    depth: int = 0
    # repr=False because parent and replies refer to each other
    parent: CommentNode | None = field(default=None, repr=False)
    replies: list[CommentNode] = field(default_factory=list, repr=False)
    # earlier versions, newest first. always empty for non-admins
    edits: list[CommentEdit] = field(default_factory=list, repr=False)


def build_tree(
    comments: list[Comment],
    text_html: Mapping[int, str | None],
    edits: Mapping[int, list[CommentEdit]] | None = None,
) -> list[CommentNode]:
    """
    Nest comments under their parents and return the top-level ones.

    Every level keeps the order of `comments`. Each reply's parent has to be in there too but can
    come after it. `text_html` and `edits` are keyed by comment id.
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
    Remove hidden comments unless a visible one is below them. Return the remaining roots.

    `keep` has ids of hidden comments to treat as visible. The nodes' `replies` are changed in
    place.
    """
    # parents come before their replies, so reversed() gets replies first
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
    # comment_start: rendered depth, at most max_depth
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
    Return the ids of new comments and the ids of comments to collapse.

    The viewer's own comments never count as new. With `collapse`, new comments and their
    ancestors stay open and every other branch is collapsed at its top comment. If there are only
    old comments, they all stay open.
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
        # stops at a node that's already open because its ancestors are too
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
    Turn the tree into a flat list of tokens so the template doesn't need recursion.

    Replies go between `replies_start` and `replies_end`, before their parent's `comment_end`.
    Everything below a comment at `max_depth` comes after its `comment_end` instead, at the same
    depth and with `reply_to` set. `new` and `collapsed` are comment ids.
    """
    # parents come before their replies, so reversed() gets replies first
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
