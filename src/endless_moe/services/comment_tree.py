"""
Comment threads as trees, and the flat token list the post template renders them from.

The functions iterate with explicit stacks: a reply chain can be deeper than Python's
recursion limit.
"""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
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


_REPLIES_END = TreeToken("replies_end")
_COMMENT_END = TreeToken("comment_end")


def flatten_tree(roots: list[CommentNode], max_depth: int = MAX_NESTING_DEPTH) -> list[TreeToken]:
    """
    Return the tree under `roots` as pre-order tokens, for markup without template recursion.

    A comment above `max_depth` with replies wraps them in `replies_start` and `replies_end`
    between its `comment_start` and `comment_end`. A comment at `max_depth` renders without
    nested replies; its descendants follow it in pre-order at `max_depth`, each with
    `reply_to` set to its parent.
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
                )
            )
            tokens.append(_COMMENT_END)
            stack.extend(reversed(item.replies))
    return tokens
