from html.parser import HTMLParser

import pytest

from endless_moe.lib import markdown as markdown_module
from endless_moe.lib.markdown import (
    MAX_NESTING,
    linked_usernames,
    plain_excerpt,
    render_markdown,
)

PREFIX = "post-abc12"
GROUP_PATHS = {"anime", "anime.seasonal", "meta", "a" * 64}

# everything the renderer supports. add new syntax here so that test_sanitizer_removes_nothing
# checks the sanitizer's allowlist against it
EVERY_CONSTRUCT = """\
# h1
## h2
### h3
#### h4
##### h5
###### h6

*em* **strong** ~~strike~~ `code` [link](https://x.test) https://x.test/bare hard\\
break ||spoiler|| >!spoiler!< ~anime @MyUser

>!spoiler paragraph

```py
fenced
```

    indented

> quote

3. three
4. four

- bullet

---

| left | center | right |
|:--|:-:|--:|
| 1 | ||2|| | 3 |
"""

# opening tag of a spoiler
S = '<span class="spoiler" tabindex="0">'
# opening tag of a spoiler paragraph
P = '<p class="spoiler" tabindex="0">'


def _render(text: str) -> str:
    return render_markdown(text, PREFIX, GROUP_PATHS)


@pytest.mark.parametrize(
    ("source", "html"),
    [
        ("*a* **b** ~~c~~", "<p><em>a</em> <strong>b</strong> <s>c</s></p>\n"),
        ("# A", "<h2>A</h2>\n"),
        ("##### E", "<h6>E</h6>\n"),
        ("###### F", "<h6>F</h6>\n"),
        ("#A", "<p>#A</p>\n"),
        ("<b>hi</b>", "<p>&lt;b&gt;hi&lt;/b&gt;</p>\n"),
        ("one\ntwo", "<p>one\ntwo</p>\n"),
        (
            "![cat](https://x.test/c.png)",
            '<p>!<a href="https://x.test/c.png" rel="nofollow ugc">cat</a></p>\n',
        ),
        ("[a](https://x.test)", '<p><a href="https://x.test" rel="nofollow ugc">a</a></p>\n'),
        ("[a](HTTP://x.test)", '<p><a href="HTTP://x.test" rel="nofollow ugc">a</a></p>\n'),
        ("[a](/~anime)", '<p><a href="/~anime" rel="nofollow ugc">a</a></p>\n'),
        ("[a](#top)", '<p><a href="#top" rel="nofollow ugc">a</a></p>\n'),
        (
            "see https://x.test/p",
            '<p>see <a href="https://x.test/p" rel="nofollow ugc">https://x.test/p</a></p>\n',
        ),
        ("`<b>`", "<p><code>&lt;b&gt;</code></p>\n"),
        ("```py\nx\n```", "<pre><code>x\n</code></pre>\n"),
    ],
)
def test_renders(source: str, html: str) -> None:
    assert _render(source) == html


@pytest.mark.parametrize("source", ["", "  \n"])
def test_blank_is_empty(source: str) -> None:
    assert _render(source) == ""


@pytest.mark.parametrize(
    "source",
    [
        "[a](javascript:alert(1))",
        "[a](data:text/html,x)",
        "[a](mailto:a@b.test)",
        "<mailto:a@b.test>",
        "<a@b.test>",
        "a@b.test",
        "mailto:a@b.test",
        "[a][r]\n\n[r]: javascript:alert(1)",
    ],
)
def test_disallowed_schemes_not_linked(source: str) -> None:
    # the source of a rejected link stays as text
    assert "<a" not in _render(source)


@pytest.mark.parametrize(
    "source",
    ["I'm an example of this.is there", "www.example.com", "example.com/x", "see //example.com/x"],
)
def test_scheme_less_bare_urls_not_linked(source: str) -> None:
    assert "<a" not in _render(source)


def test_table_alignment_classes() -> None:
    html = _render("| a | b | c | d |\n|:--|:-:|--:|---|\n| 1 | 2 | 3 | 4 |")

    assert '<th class="align-left">a</th>' in html
    assert '<td class="align-center">2</td>' in html
    assert '<td class="align-right">3</td>' in html
    assert "<td>4</td>" in html
    assert "style" not in html


def test_no_style_attributes() -> None:
    assert "style" not in _render(EVERY_CONSTRUCT)


@pytest.mark.parametrize(
    "source",
    [
        "> " * 60 + "deep <words>",
        "".join("  " * i + "- x\n" for i in range(60)) + "  " * 60 + "- deep <words>",
    ],
)
def test_nesting_capped_without_losing_text(source: str) -> None:
    html = _render(source + "\n\nafter")

    assert "deep &lt;words&gt;" in html
    assert html.count("<blockquote>") + html.count("<li>") <= MAX_NESTING
    assert html.endswith("<p>after</p>\n")


def test_nesting_overflow_ends_at_container() -> None:
    # the item after the text past the limit is still a list item
    source = "".join("  " * i + "- x\n" for i in range(12)) + "- shallow"

    assert "<li>shallow</li>" in _render(source)


class _Structure(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, list[tuple[str, str | None]]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # only the sanitizer adds rel
        self.elements.append((tag, sorted(a for a in attrs if a[0] != "rel")))


def _structure(html: str) -> list[tuple[str, list[tuple[str, str | None]]]]:
    parser = _Structure()
    parser.feed(html)
    return parser.elements


def test_sanitizer_removes_nothing() -> None:
    # compares only tags and attributes because nh3 writes text and void tags differently
    unsanitized = markdown_module._md.render(
        EVERY_CONSTRUCT, {"docId": PREFIX, "group_paths": GROUP_PATHS, "mentions": []}
    )

    assert _structure(_render(EVERY_CONSTRUCT)) == _structure(unsanitized)


@pytest.mark.parametrize(
    ("source", "content"),
    [
        ("a ||b|| c", f"a {S}b</span> c"),
        (
            "||**b** [l](https://x.test)||",
            f'{S}<strong>b</strong> <a href="https://x.test" rel="nofollow ugc">l</a></span>',
        ),
        ("[||a||](https://x.test)", f'<a href="https://x.test" rel="nofollow ugc">{S}a</span></a>'),
        ("a||b||c||d||", f"a{S}b</span>c{S}d</span>"),
        ("||a\nb||", f"{S}a\nb</span>"),
        ("||||", "||||"),
        ("|||a|||", "|||a|||"),
        ("|| b||", "|| b||"),
        ("||b ||", "||b ||"),
        ("||b", "||b"),
        ("a | b", "a | b"),
        ("\\|\\|b\\|\\|", "||b||"),
        ("`||b||`", "<code>||b||</code>"),
        ("a >!b!< c", f"a {S}b</span> c"),
        (">!b!< c", f"{S}b</span> c"),
        ("x >!a >!b!<", f"x &gt;!a {S}b</span>"),
        ("a >!b\nc!<", f"a {S}b\nc</span>"),
        ("a >! b!<", "a &gt;! b!&lt;"),
        ("a >!b !<", "a &gt;!b !&lt;"),
        ("a !<b>!", "a !&lt;b&gt;!"),
        ("a >!< b", "a &gt;!&lt; b"),
        ("a >!<b!<", f"a {S}&lt;b</span>"),
        ("a \\>!b!<", "a &gt;!b!&lt;"),
        ("a >!b!\\<", "a &gt;!b!&lt;"),
        ("a ||b >!c|| d!<", f"a {S}b &gt;!c</span> d!&lt;"),
        ("`>!b!<`", "<code>&gt;!b!&lt;</code>"),
        ("||*a* ~~b~~ `c`||", f"{S}<em>a</em> <s>b</s> <code>c</code></span>"),
        ("x >!*a* ~~b~~ `c`!<", f"x {S}<em>a</em> <s>b</s> <code>c</code></span>"),
        ("||a `||` b||", f"{S}a <code>||</code> b</span>"),
        ("x >!a `!<` b!<", f"x {S}a <code>!&lt;</code> b</span>"),
        (
            "x >!https://x.test!<",
            f'x {S}<a href="https://x.test" rel="nofollow ugc">https://x.test</a></span>',
        ),
    ],
)
def test_spoilers(source: str, content: str) -> None:
    assert _render(source) == f"<p>{content}</p>\n"


def test_spoiler_not_across_paragraphs() -> None:
    assert _render("||a\n\nb||") == "<p>||a</p>\n<p>b||</p>\n"


@pytest.mark.parametrize(
    ("source", "html"),
    [
        (">!a\nb", f"{P}a\nb</p>\n"),
        (">! a **b**", f"{P}a <strong>b</strong></p>\n"),
        (">!a >!b!< c", f"{P}a {S}b</span> c</p>\n"),
        (">!a\n\n>!b", f"{P}a</p>\n{P}b</p>\n"),
        ("a\n>!b", f"<p>a</p>\n{P}b</p>\n"),
        ("- >!a\n- b", f"<ul>\n<li>\n{P}a</p>\n</li>\n<li>b</li>\n</ul>\n"),
        ("> >!a", f"<blockquote>\n{P}a</p>\n</blockquote>\n"),
        (">!a!\\<", f"{P}a!&lt;</p>\n"),
        (">!", "<p>&gt;!</p>\n"),
        (">!<", "<p>&gt;!&lt;</p>\n"),
        (">!a!< b", f"<p>{S}a</span> b</p>\n"),
        (
            ">!a [l](https://x.test)",
            f'{P}a <a href="https://x.test" rel="nofollow ugc">l</a></p>\n',
        ),
        ("> !a", "<blockquote>\n<p>!a</p>\n</blockquote>\n"),
        # a line that starts with `>` continues the quote above it
        ("> a\n>!b", "<blockquote>\n<p>a\n!b</p>\n</blockquote>\n"),
        ("    >!a", "<pre><code>&gt;!a\n</code></pre>\n"),
    ],
)
def test_spoiler_paragraphs(source: str, html: str) -> None:
    assert _render(source) == html


@pytest.mark.parametrize(
    ("row", "cells"),
    [
        ("| Ep | ||Kirito dies|| |", ["<td>Ep</td>", f"<td>{S}Kirito dies</span></td>"]),
        ("| a || b |", ["<td>a</td>", "<td></td>", "<td>b</td>"]),
        ("| a ||b|| c |", [f"<td>a {S}b</span> c</td>"]),
        ("|a||b|", ["<td>a</td>", "<td></td>", "<td>b</td>"]),
        ("|a||b||c|", [f"<td>a{S}b</span>c</td>"]),
        ("| \\|\\|x\\|\\| |", ["<td>||x||</td>"]),
        ("| ||a || ||b|| |", [f"<td>||a || {S}b</span></td>"]),
        ("| >!a|b!< | c |", [f"<td>{S}a|b</span></td>", "<td>c</td>"]),
        ("| x >!< | y |", ["<td>x &gt;!&lt;</td>", "<td>y</td>"]),
        ("| >!a!< | >!b!< |", [f"<td>{S}a</span></td>", f"<td>{S}b</span></td>"]),
        ("| >!a | b!< |", [f"<td>{S}a | b</span></td>"]),
        ("| >! a | b!< |", ["<td>&gt;! a</td>", "<td>b!&lt;</td>"]),
        ("| >!a | b |", ["<td>&gt;!a</td>", "<td>b</td>"]),
        ("| >!a >!b!< c |", [f"<td>&gt;!a {S}b</span> c</td>"]),
        ("| >!a ||b|c|| d!< |", [f"<td>{S}a {S}b|c</span> d</span></td>"]),
    ],
)
def test_table_cells(row: str, cells: list[str]) -> None:
    header = "| h1 | h2 | h3 |\n|---|---|---|\n"
    html = _render(header + row)

    body = html[html.index("<tbody>") :]
    assert [line for line in body.splitlines() if line.startswith("<td")][: len(cells)] == cells


# table examples 198-205 from the GFM 0.29 spec, with classes instead of align attributes
@pytest.mark.parametrize(
    ("source", "html"),
    [
        (
            "| foo | bar |\n| --- | --- |\n| baz | bim |",
            "<table>\n<thead>\n<tr>\n<th>foo</th>\n<th>bar</th>\n</tr>\n</thead>\n"
            "<tbody>\n<tr>\n<td>baz</td>\n<td>bim</td>\n</tr>\n</tbody>\n</table>\n",
        ),
        (
            "| abc | defghi |\n:-: | -----------:\nbar | baz",
            '<table>\n<thead>\n<tr>\n<th class="align-center">abc</th>\n'
            '<th class="align-right">defghi</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n'
            '<td class="align-center">bar</td>\n<td class="align-right">baz</td>\n</tr>\n'
            "</tbody>\n</table>\n",
        ),
        (
            "| f\\|oo  |\n| ------ |\n| b `\\|` az |\n| b **\\|** im |",
            "<table>\n<thead>\n<tr>\n<th>f|oo</th>\n</tr>\n</thead>\n<tbody>\n<tr>\n"
            "<td>b <code>|</code> az</td>\n</tr>\n<tr>\n<td>b <strong>|</strong> im</td>\n"
            "</tr>\n</tbody>\n</table>\n",
        ),
        (
            "| abc | def |\n| --- | --- |\n| bar | baz |\n> bar",
            "<table>\n<thead>\n<tr>\n<th>abc</th>\n<th>def</th>\n</tr>\n</thead>\n"
            "<tbody>\n<tr>\n<td>bar</td>\n<td>baz</td>\n</tr>\n</tbody>\n</table>\n"
            "<blockquote>\n<p>bar</p>\n</blockquote>\n",
        ),
        (
            "| abc | def |\n| --- | --- |\n| bar | baz |\nbar\n\nbar",
            "<table>\n<thead>\n<tr>\n<th>abc</th>\n<th>def</th>\n</tr>\n</thead>\n"
            "<tbody>\n<tr>\n<td>bar</td>\n<td>baz</td>\n</tr>\n<tr>\n<td>bar</td>\n"
            "<td></td>\n</tr>\n</tbody>\n</table>\n<p>bar</p>\n",
        ),
        (
            "| abc | def |\n| --- |\n| bar |",
            "<p>| abc | def |\n| --- |\n| bar |</p>\n",
        ),
        (
            "| abc | def |\n| --- | --- |\n| bar |\n| bar | baz | boo |",
            "<table>\n<thead>\n<tr>\n<th>abc</th>\n<th>def</th>\n</tr>\n</thead>\n"
            "<tbody>\n<tr>\n<td>bar</td>\n<td></td>\n</tr>\n<tr>\n<td>bar</td>\n"
            "<td>baz</td>\n</tr>\n</tbody>\n</table>\n",
        ),
        (
            "| abc | def |\n| --- | --- |",
            "<table>\n<thead>\n<tr>\n<th>abc</th>\n<th>def</th>\n</tr>\n</thead>\n</table>\n",
        ),
    ],
)
def test_ordinary_tables_unchanged(source: str, html: str) -> None:
    assert _render(source) == html


@pytest.mark.parametrize("tag", ["span", "p"])
def test_spoiler_tabindex_only_zero(tag: str) -> None:
    assert markdown_module._sanitize(f'<{tag} tabindex="-1">a</{tag}>') == f"<{tag}>a</{tag}>"


def _link(href: str, text: str) -> str:
    return f'<a href="{href}" rel="nofollow ugc">{text}</a>'


@pytest.mark.parametrize(
    ("source", "content"),
    [
        ("see ~anime", f"see {_link('/~anime', '~anime')}"),
        ("~Anime.Seasonal.", f"{_link('/~anime.seasonal', '~Anime.Seasonal')}."),
        ("(~anime,", f"({_link('/~anime', '~anime')},"),
        ("**~anime**", f"<strong>{_link('/~anime', '~anime')}</strong>"),
        ("~" + "a" * 64, _link("/~" + "a" * 64, "~" + "a" * 64)),
        ("~example", "~example"),
        ("~anime.example", "~anime.example"),
        ("~anime/9ddnw", _link("/~anime/9ddnw", "~anime/9ddnw")),
        (
            "~Anime/wiki/Recommendations.",
            f"{_link('/~anime/wiki/Recommendations', '~Anime/wiki/Recommendations')}.",
        ),
        ("~anime/test?", f"{_link('/~anime/test', '~anime/test')}?"),
        ("~anime/wiki?page=2#top", _link("/~anime/wiki?page=2#top", "~anime/wiki?page=2#top")),
        ("~anime/x?a=1&b=2", _link("/~anime/x?a=1&amp;b=2", "~anime/x?a=1&amp;b=2")),
        ("(~anime/wiki)", f"({_link('/~anime/wiki', '~anime/wiki')})"),
        ("~anime/", f"{_link('/~anime', '~anime')}/"),
        ("||~anime/x||", f"{S}{_link('/~anime/x', '~anime/x')}</span>"),
        ("~example/wiki", "~example/wiki"),
        ("~anime_", "~anime_"),
        ("hi @Some_user.", f"hi {_link('/user/Some_user', '@Some_user')}."),
        ("@name_", f"{_link('/user/name', '@name')}_"),
        ("||@bob||", f"{S}{_link('/user/bob', '@bob')}</span>"),
        ("@ab", "@ab"),
        ("@" + "a" * 26, "@" + "a" * 26),
        ("@@name", "@@name"),
        ("~~s~~", "<s>s</s>"),
        ("a@b.test", "a@b.test"),
        ("x~anime", "x~anime"),
        ("/~anime", "/~anime"),
        ("~ anime", "~ anime"),
        ("`~anime`", "<code>~anime</code>"),
        ("[go ~anime](https://x.test)", _link("https://x.test", "go ~anime")),
    ],
)
def test_group_and_user_links(source: str, content: str) -> None:
    assert _render(source) == f"<p>{content}</p>\n"


@pytest.mark.parametrize(
    ("source", "content"),
    [
        ("||https://x.test||", f"{S}{_link('https://x.test', 'https://x.test')}</span>"),
        ("~~https://x.test~~", f"<s>{_link('https://x.test', 'https://x.test')}</s>"),
        ("https://x.test|~*", f"{_link('https://x.test', 'https://x.test')}|~*"),
        ("https://x.test/a|b", _link("https://x.test/a%7Cb", "https://x.test/a|b")),
        ("https://x.test/~u/", _link("https://x.test/~u/", "https://x.test/~u/")),
    ],
)
def test_bare_url_trailing_delimiters(source: str, content: str) -> None:
    assert _render(source) == f"<p>{content}</p>\n"


@pytest.mark.parametrize("source", ["://x.test", "foo://x.test", "ftp://x.test"])
def test_bare_url_needs_known_scheme(source: str) -> None:
    assert "<a" not in _render(source)


def test_bare_url_is_one_link() -> None:
    html = _render("https://example.com/a^b||c~d")

    assert html.count("<a") == 1
    assert "<sup" not in html
    assert "<span" not in html
    assert 'href="/~' not in html


@pytest.mark.parametrize(
    "source",
    [
        '<span class="official-label">Moderator</span>',
        '<div class="official official-admin">x</div>',
        '<p class="official-label official-moderator">Admin</p>',
    ],
)
def test_markdown_cannot_produce_mark(source: str) -> None:
    # raw HTML is escaped, so its classes never reach an element
    assert all(not attrs for _, attrs in _structure(_render(source)))


def test_linked_usernames_plain() -> None:
    assert linked_usernames("hi @alice and @bob.") == ["alice", "bob"]


@pytest.mark.parametrize(
    "source",
    [
        "- @alice",
        "> @alice",
        "1. text\n   - @alice",
        "||@alice||",
        ">!@alice!<",
        ">!@alice\n\ntext",
    ],
)
def test_linked_usernames_in_list_blockquote_spoiler(source: str) -> None:
    assert linked_usernames(source) == ["alice"]


def test_linked_usernames_in_table_cell() -> None:
    assert linked_usernames("| a | b |\n|---|---|\n| @alice | x @bob |") == ["alice", "bob"]


def test_linked_usernames_code_span() -> None:
    assert linked_usernames("`@alice` @bob") == ["bob"]


def test_linked_usernames_code_block() -> None:
    assert linked_usernames("```\n@alice\n```\n\n    @bob\n\n@carol") == ["carol"]


def test_linked_usernames_inside_link_text() -> None:
    assert linked_usernames("[@alice](https://x.test) [hi @bob](https://x.test) @carol") == [
        "carol"
    ]


def test_linked_usernames_email_like() -> None:
    assert linked_usernames("a@bob.test x@alice") == []


def test_linked_usernames_double_at() -> None:
    assert linked_usernames("@@alice") == []


def test_linked_usernames_duplicates_and_case_kept() -> None:
    assert linked_usernames("@Alice @alice @ALICE") == ["Alice", "alice", "ALICE"]


@pytest.mark.parametrize("source", ["", "  \n"])
def test_linked_usernames_blank_text(source: str) -> None:
    assert linked_usernames(source) == []


def test_plain_excerpt_inline_spoiler() -> None:
    html = render_markdown("Hello ||secret|| world", PREFIX, set())
    assert plain_excerpt(html) == "Hello [spoiler] world"


def test_plain_excerpt_angle_spoiler() -> None:
    html = render_markdown("Hello >!secret **bold**!< world", PREFIX, set())
    assert plain_excerpt(html) == "Hello [spoiler] world"


def test_plain_excerpt_paragraph_spoiler() -> None:
    html = render_markdown(">!whole secret paragraph!<\n\nafter", PREFIX, set())
    assert plain_excerpt(html) == "[spoiler] after"


def test_plain_excerpt_unclosed_paragraph_spoiler() -> None:
    html = render_markdown(">!whole *secret* paragraph\n\nafter", PREFIX, set())
    assert plain_excerpt(html) == "[spoiler] after"


def test_plain_excerpt_blocks_and_entities() -> None:
    assert plain_excerpt("<p>a &amp; b</p><ul><li>c</li></ul>") == "a & b c"


def test_plain_excerpt_line_break_and_inline_tags() -> None:
    html = render_markdown("one\\\ntwo **bold**[link](https://x.test)", PREFIX, set())
    assert plain_excerpt(html) == "one two boldlink"


def test_plain_excerpt_cut_at_word() -> None:
    excerpt = plain_excerpt("<p>" + "word " * 100 + "</p>")
    assert excerpt is not None
    assert excerpt.endswith(" word…")
    assert len(excerpt) <= 201


def test_plain_excerpt_cut_long_word() -> None:
    assert plain_excerpt("<p>" + "x" * 300 + "</p>", limit=10) == "x" * 10 + "…"


def test_plain_excerpt_at_limit_uncut() -> None:
    assert plain_excerpt("<p>" + "x" * 10 + "</p>", limit=10) == "x" * 10


def test_plain_excerpt_short_uncut() -> None:
    assert plain_excerpt("<p>short</p>") == "short"


@pytest.mark.parametrize("html", ["", "<p> </p>"])
def test_plain_excerpt_empty(html: str) -> None:
    assert plain_excerpt(html) is None
