"""
Convert user-written Markdown to sanitized HTML.

This is CommonMark plus tables, strikethrough, spoilers, bare http(s) links and `~group` and `@user`
links. Raw HTML and images render as text. Headings start at `<h2>` and links can only be `http`,
`https` or relative.

Spoilers are `||text||` or `>!text!<`. A paragraph starting with an unclosed `>!` is a spoiler as a
whole.
"""

import re
import types
from collections.abc import Collection
from html.parser import HTMLParser

import nh3
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.renderer import RendererHTML
from markdown_it.rules_block import StateBlock
from markdown_it.rules_block.paragraph import paragraph
from markdown_it.rules_block.table import table
from markdown_it.rules_core import StateCore
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.state_inline import Delimiter
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict

from endless_moe.lib.group_paths import GROUP_PATH_PATTERN
from endless_moe.lib.usernames import USERNAME_PATTERN

# nesting depth past which the rest of a container renders as escaped text. a blockquote counts as 1
# and a list level as 2
MAX_NESTING = 20

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# the scheme of a bare link, matched against the text before its `://`
_LINK_SCHEME = re.compile(r"(?<![a-z0-9.+-])[a-z][a-z0-9.+-]*$", re.IGNORECASE)
_ALIGN_STYLE = re.compile(r"^text-align:(left|center|right)$")

# the sanitizer allows exactly what the renderer emits
_ALLOWED_TAGS = {
    "p", "br", "hr", "h2", "h3", "h4", "h5", "h6", "em", "strong", "s", "code", "pre",
    "blockquote", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td", "a", "span",
}  # fmt: skip
_ALLOWED_ATTRIBUTES = {"a": {"href"}, "ol": {"start"}}
_ALLOWED_ATTRIBUTE_VALUES = {"span": {"tabindex": {"0"}}, "p": {"tabindex": {"0"}}}
_ALIGN_CLASSES = {"align-left", "align-center", "align-right"}
_ALLOWED_CLASSES = {
    "th": _ALIGN_CLASSES,
    "td": _ALIGN_CLASSES,
    "span": {"spoiler"},
    "p": {"spoiler"},
}

_PIPE = ord("|")
# delimiter marker of both `>!` and `!<`
_ANGLE = ord(">")
# two pipes, neither escaped nor part of a longer run
_PIPE_PAIR = re.compile(r"(?<![|\\])\|\|(?!\|)")
# unescaped, with the same spacing rules as in _spoiler_tokenize
_ANGLE_OPENER = re.compile(r"(?<!\\)>!(?=\S)")
_ANGLE_CLOSER = re.compile(r"(?<=[^\s\\])!<")

# matches any case. the link is lowercased because group routes are. the lookahead stops a match
# that is the start of a longer word. a link continues through `/` and the characters after it so
# that `~anime/9ddnw/title` links to that post
_GROUP_LINK = re.compile(
    rf"~(?P<path>{GROUP_PATH_PATTERN})(?![a-z0-9_])(?P<rest>/[A-Za-z0-9_.%+=&?#/-]*)?",
    re.IGNORECASE,
)
# dropped from the end of a group link's path: sentence punctuation, an empty query or fragment
_GROUP_LINK_TRAILING = "./?#&"
_USER_LINK = re.compile(rf"@({USERNAME_PATTERN})(?![0-9A-Za-z])")
# a `~` or `@` after one of these is part of something else: `a@b.test`, `x~a`, `/~a`, `@@a`
_BEFORE_NO_LINK = re.compile(r"[\w~@/]")


class _MarkdownIt(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        # covers links, autolinks, reference definitions and bare URLs
        match = _SCHEME.match(url)
        return match is None or match[0].lower() in {"http:", "https:"}


def _adjust_tokens(state: StateCore) -> None:
    for i, token in enumerate(state.tokens):
        if token.type in {"heading_open", "heading_close"}:
            # the page's <h1> is the post title
            token.tag = f"h{min(int(token.tag[1]) + 1, 6)}"
        elif token.type in {"th_open", "td_open"}:
            # inline styles are blocked by the CSP, so use a class for table alignment instead
            style = token.attrs.pop("style", None)
            if isinstance(style, str) and (match := _ALIGN_STYLE.match(style)):
                token.attrSet("class", f"align-{match[1]}")
        elif token.type == "fence":
            # drops the `language-*` class. there's no syntax highlighting and the sanitizer doesn't
            # allow a class on <code>
            token.info = ""
        elif token.type == "paragraph_open" and token.meta.get("spoiler"):
            # inline parsing already turned a closed `>!…!<` into a spoiler span. an unclosed `>!`
            # is still text at the start of the first token
            children = state.tokens[i + 1].children or []
            first = children[0]
            # `>!<` is an emoticon
            if (
                first.type != "text"
                or not first.content.startswith(">!")
                or first.content[2:3] == "<"
            ):
                continue
            rest = first.content[2:].lstrip()
            if not rest and len(children) == 1:
                continue
            first.content = rest
            token.attrs = {"class": "spoiler", "tabindex": "0"}
            # paragraphs in tight lists are hidden but the spoiler needs its <p>
            token.hidden = state.tokens[i + 2].hidden = False


def _nesting_overflow(state: StateBlock, start_line: int, end_line: int, silent: bool) -> bool:
    # markdown-it drops the rest of a container past maxNesting. this keeps it as text. it's
    # registered without `alt`, so it's never called with `silent`
    if state.level < MAX_NESTING:
        return False
    line = start_line
    # markdown-it ends a container at the same place, the first non-empty line indented less than
    # the block
    while line < end_line and (state.isEmpty(line) or state.sCount[line] >= state.blkIndent):
        line += 1
    token = state.push("nesting_overflow", "p", 0)
    token.content = state.getLines(start_line, line, state.blkIndent, False)
    token.map = [start_line, line]
    state.line = line
    return True


def _render_nesting_overflow(
    self: RendererHTML, tokens: list[Token], idx: int, options: OptionsDict, env: EnvType
) -> str:
    return f"<p>{escapeHtml(tokens[idx].content)}</p>\n"


def _spoiler_paragraph(state: StateBlock, start_line: int, end_line: int, silent: bool) -> bool:
    # runs before the blockquote rule, which would take the `>`. _adjust_tokens makes the paragraph
    # a spoiler if no `!<` closes the `>!`
    pos = state.bMarks[start_line] + state.tShift[start_line]
    if state.sCount[start_line] - state.blkIndent >= 4 or not state.src.startswith(">!", pos):
        return False
    if not silent:
        index = len(state.tokens)
        paragraph(state, start_line, end_line, silent)
        state.tokens[index].meta["spoiler"] = True
    return True


def _spoiler_tokenize(state: StateInline, silent: bool) -> bool:
    # each run of pipes becomes one text token. a run of exactly two is also a delimiter. `>!` only
    # opens and `!<` only closes
    start = state.pos
    src = state.src
    if silent:
        return False
    if src[start] == "|":
        end = start
        while end < state.posMax and src[end] == "|":
            end += 1
        marker = _PIPE if end - start == 2 else None
    elif src.startswith((">!", "!<"), start, state.posMax):
        end = start + 2
        marker = _ANGLE
    else:
        return False
    state.push("text", "", 0).content = src[start:end]
    if marker is not None:
        state.delimiters.append(
            Delimiter(
                marker=marker,
                length=0,  # skips the emphasis "rule of 3" pairing check
                token=len(state.tokens) - 1,
                end=-1,
                open=src[start] != "!" and end < state.posMax and not src[end].isspace(),
                close=src[start] != ">" and start > 0 and not src[start - 1].isspace(),
            )
        )
    state.pos = end
    return True


def _spoiler_pairs(state: StateInline, delimiters: list[Delimiter]) -> None:
    # balance_pairs sets `end` on each opener matched to a closer
    for opener in delimiters:
        if opener.marker not in {_PIPE, _ANGLE} or opener.end == -1:
            continue
        # replaces the two delimiters' text tokens
        closer = delimiters[opener.end]
        state.tokens[opener.token] = Token(
            "spoiler_open",
            "span",
            1,
            attrs={"class": "spoiler", "tabindex": "0"},
            markup=state.tokens[opener.token].content,
        )
        state.tokens[closer.token] = Token(
            "spoiler_close", "span", -1, markup=state.tokens[closer.token].content
        )


def _spoiler_post_process(state: StateInline) -> None:
    _spoiler_pairs(state, state.delimiters)
    # delimiters inside link text
    for meta in state.tokens_meta:
        if meta and "delimiters" in meta:
            _spoiler_pairs(state, meta["delimiters"])


def _linkify(state: StateInline, silent: bool) -> bool:
    # markdown-it's linkify rule, but a trailing `|` or `~` is also left out of the link because
    # they close `||spoilers||` and `~~strikethrough~~`
    pos = state.pos
    # silent mode leaves `state.pending` empty, so markdown-it's own rule never matches there
    if silent or state.linkLevel > 0 or not state.src.startswith("://", pos):
        return False
    # searching all of `state.pending` at every `://` is slow on long text. 11 characters is more
    # than any scheme linkify knows
    if not (match := _LINK_SCHEME.search(state.pending[-11:])):
        return False
    proto = match[0]
    assert state.md.linkify is not None
    if not (link := state.md.linkify.match_at_start(state.src[pos - len(proto) :])):
        return False
    url: str = link.url.rstrip("*|~")
    full_url = state.md.normalizeLink(url)
    if not state.md.validateLink(full_url):
        return False
    state.pending = state.pending[: -len(proto)]
    token = state.push("link_open", "a", 1)
    token.attrs = {"href": full_url}
    token.markup = "linkify"
    token.info = "auto"
    state.push("text", "", 0).content = state.md.normalizeLinkText(url)
    token = state.push("link_close", "a", -1)
    token.markup = "linkify"
    token.info = "auto"
    state.pos += len(url) - len(proto)
    return True


def _group_and_user_links(state: StateInline, silent: bool) -> bool:
    start = state.pos
    if state.linkLevel > 0 or (start > 0 and _BEFORE_NO_LINK.match(state.src[start - 1])):
        return False
    if state.src[start] == "~":
        match = _GROUP_LINK.match(state.src, start, state.posMax)
        if match is None or match["path"].lower() not in state.env["group_paths"]:
            return False
        rest = (match["rest"] or "").rstrip(_GROUP_LINK_TRAILING)
        href = f"/~{match['path'].lower()}{rest}"
        end = match.end("path") + len(rest)
    elif state.src[start] == "@":
        match = _USER_LINK.match(state.src, start, state.posMax)
        if match is None:
            return False
        href = f"/user/{match[1]}"
        end = match.end()
        if not silent:
            state.env["mentions"].append(match[1])
    else:
        return False
    if not silent:
        state.push("link_open", "a", 1).attrs = {"href": href}
        state.push("text", "", 0).content = state.src[start:end]
        state.push("link_close", "a", -1)
    state.pos = end
    return True


def _spoiler_spans(line: str) -> list[tuple[int, int]]:
    """
    Find the `(start, end)` ranges of the spoilers in a table row, including their delimiters.

    They're sorted by start. What counts as a delimiter has to match `_spoiler_tokenize`. A `>!`
    pairs with the next `!<`.
    """
    pairs = [match.span() for match in _PIPE_PAIR.finditer(line)]
    spans = []
    i = 0
    while i < len(pairs):
        start, opener_end = pairs[i]
        i += 1
        if opener_end == len(line) or line[opener_end].isspace():
            continue
        while i < len(pairs) and line[pairs[i][0] - 1].isspace():
            i += 1
        if i < len(pairs):
            spans.append((start, pairs[i][1]))
            i += 1
    closers = [match.start() for match in _ANGLE_CLOSER.finditer(line)]
    j = 0
    span_end = 0
    for match in _ANGLE_OPENER.finditer(line):
        if match.start() < span_end:
            continue
        # a `!<` that shares the opener's `!` isn't a closer, like in `>!<`
        while j < len(closers) and closers[j] < match.end():
            j += 1
        if j == len(closers):
            break
        span_end = closers[j] + 2
        spans.append((match.start(), span_end))
        j += 1
    return sorted(spans)


def _split_cells(line: str) -> list[str]:
    """
    Split a table row on `|` like GFM, except inside spoilers.

    `\\|` is a literal pipe. Next to another pipe it keeps its backslash so that the inline escape
    rule makes `\\|\\|x\\|\\|` literal text instead of a spoiler.
    """
    spans = iter(_spoiler_spans(line))
    span = next(spans, None)
    cells: list[str] = []
    cell = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and line[i + 1 : i + 2] == "|":
            adjacent = line[i - 1 : i] == "|" or line[i + 2 : i + 3] == "|"
            cell += "\\|" if adjacent else "|"
            i += 2
            continue
        while span is not None and i >= span[1]:
            span = next(spans, None)
        if ch == "|" and (span is None or i < span[0]):
            cells.append(cell)
            cell = ""
        else:
            cell += ch
        i += 1
    cells.append(cell)
    return cells


# a copy of markdown-it's table rule that uses _split_cells in place of its `escapedSplit`
assert "escapedSplit" in table.__code__.co_names
_table = types.FunctionType(
    table.__code__, {**table.__globals__, "escapedSplit": _split_cells}, table.__name__
)


# one past MAX_NESTING so that _nesting_overflow handles that level before markdown-it drops it
_md = (
    _MarkdownIt("commonmark", {"html": False, "linkify": True, "maxNesting": MAX_NESTING + 1})
    .enable(["table", "strikethrough", "linkify"])
    .disable("image")
)
# None only when linkify-it-py is missing
assert _md.linkify is not None
# bare URLs link only with an http or https scheme: scheme-less text like `this.is` or
# `www.example.com` stays text
_md.linkify.set({"fuzzy_email": False, "fuzzy_link": False}).add("//", None)
_md.core.ruler.push("adjust_tokens", _adjust_tokens)
_md.inline.ruler.at("linkify", _linkify)
_md.block.ruler.at("table", _table)
_md.block.ruler.before("table", "nesting_overflow", _nesting_overflow)
_md.block.ruler.before(
    "blockquote",
    "spoiler_paragraph",
    _spoiler_paragraph,
    {"alt": ["paragraph", "reference", "blockquote", "list"]},
)
_md.inline.add_terminator_char("|")
_md.inline.add_terminator_char(">")
_md.inline.ruler.after("strikethrough", "spoiler", _spoiler_tokenize)
_md.inline.ruler2.before("fragments_join", "spoiler", _spoiler_post_process)
_md.inline.add_terminator_char("~")
_md.inline.add_terminator_char("@")
_md.inline.ruler.after("strikethrough", "group_and_user_links", _group_and_user_links)
_md.add_render_rule("nesting_overflow", _render_nesting_overflow)


def _sanitize(html: str) -> str:
    return nh3.clean(
        html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        tag_attribute_values=_ALLOWED_ATTRIBUTE_VALUES,
        allowed_classes=_ALLOWED_CLASSES,
        link_rel="nofollow ugc",
        url_schemes={"http", "https"},
    )


def render_markdown(text: str, id_prefix: str, group_paths: Collection[str]) -> str:
    """
    Render Markdown as sanitized HTML. Blank text renders as "".

    `id_prefix` is the prefix for generated element ids. `~group` links only render for paths in
    `group_paths`.
    """
    if not text.strip():
        return ""
    env: EnvType = {"docId": id_prefix, "group_paths": group_paths, "mentions": []}
    return _sanitize(_md.render(text, env))


def linked_usernames(text: str) -> list[str]:
    """
    List the names in the `@name` links that rendering `text` makes, in order.

    Names are as written without the `@`. Repeats are kept.
    """
    env: EnvType = {"docId": "", "group_paths": (), "mentions": []}
    _md.parse(text, env)
    mentions: list[str] = env["mentions"]
    return mentions


# elements that don't separate words. all others do
_INLINE_TAGS = {"a", "em", "strong", "s", "code", "span"}
# elements the renderer emits without an end tag
_VOID_TAGS = {"br", "hr"}


class _ExcerptParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        # how many elements are open, counting from the outermost spoiler. 0 outside spoilers
        self.spoiler_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _INLINE_TAGS:
            self.parts.append(" ")
        if tag in _VOID_TAGS:
            return
        if self.spoiler_depth:
            self.spoiler_depth += 1
        elif "spoiler" in (dict(attrs).get("class") or "").split():
            self.parts.append("[spoiler]")
            self.spoiler_depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self.spoiler_depth:
            self.spoiler_depth -= 1
        if tag not in _INLINE_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.spoiler_depth:
            self.parts.append(data)


def plain_excerpt(html: str, limit: int = 200) -> str | None:
    """
    Shorten HTML from `render_markdown` to one line of plain text. None if it has no text.

    Each spoiler's content is replaced with "[spoiler]". Text longer than `limit` is cut at a space
    if possible and gets a "…" at the end.
    """
    parser = _ExcerptParser()
    parser.feed(html)
    parser.close()
    text = " ".join("".join(parser.parts).split())
    if not text:
        return None
    if len(text) <= limit:
        return text
    # a space right after the limit is a word boundary too
    space = text.rfind(" ", 0, limit + 1)
    return (text[:space] if space > 0 else text[:limit]) + "…"
