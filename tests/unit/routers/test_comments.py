import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Comment, CommentEdit, Post, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import (
    CommentEditInvalid,
    CommentInvalid,
    CommentsLocked,
    NotCommentAuthor,
    Thread,
)
from endless_moe.services.mod_log import LogEntry
from endless_moe.services.mod_notes import ModNoteSummary

AUTHOR = User(id=8, username="Commenter")
AUTHOR_VIEWER = Viewer(id=8, username="Commenter", is_admin=False, grants=frozenset(), ban=None)
COMMENTS_URL = "/~anime/abc123/comments"


def _comment(
    id: int, slug: str, parent_id: int | None = None, *, text_html: str = "<p>x</p>"
) -> Comment:
    return Comment(
        id=id,
        slug=slug,
        parent_id=parent_id,
        text="x",
        text_html=text_html,
        tags=[],
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        user=AUTHOR,
    )


def _thread(comments: list[Comment]) -> Thread:
    roots = build_tree(comments, {c.id: c.text_html or "" for c in comments})
    return Thread(None, flatten_tree(roots), len(comments))


def _chain(length: int) -> list[Comment]:
    # comment n replies to comment n - 1
    return [_comment(n, f"c{n}", n - 1 if n else None) for n in range(length)]


class _Page(HTMLParser):
    """Records every id, and each comment's attributes and enclosing articles and lists."""

    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.comments: dict[str, dict[str, str | None]] = {}
        # per comment id: the ids or classes of the articles and lists around it, outermost first
        self.enclosing: dict[str, list[str]] = {}
        self._open: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        id = attributes.get("id")
        if id is not None:
            self.ids.append(id)
        if tag == "article" and attributes.get("class") == "comment":
            assert id is not None
            self.comments[id] = attributes
            self.enclosing[id] = list(self._open)
        # only tracks elements that always have an end tag
        if tag in ("article", "ol"):
            self._open.append(id or attributes.get("class") or tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("article", "ol"):
            self._open.pop()


def _parse(html: str) -> _Page:
    page = _Page()
    page.feed(html)
    return page


def _section(html: str) -> str:
    start = html.index('<section class="comments"')
    return html[start : html.index("</section>", start)]


@pytest.fixture
def post(post_service: MagicMock, make_post: Callable[..., Post]) -> Post:
    post = make_post()
    post_service.post.return_value = post
    return post


def test_tree_nests(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = _thread(
        [_comment(1, "a"), _comment(2, "a1", 1), _comment(3, "b")]
    )

    page = _parse(client.get(post.url_path).text)

    assert page.enclosing["comment-a"][-1] == "comment-tree"
    assert page.enclosing["comment-a1"][-2:] == ["comment-a", "comment-tree-replies rail-1"]
    assert page.enclosing["comment-b"][-1] == "comment-tree"
    a, a1 = page.comments["comment-a"], page.comments["comment-a1"]
    assert (a["data-comment-depth"], a["data-comment-replies"]) == ("0", "1")
    assert (a1["data-comment-depth"], a1["data-comment-replies"]) == ("1", "0")
    assert (a["data-comment-descendants"], a1["data-comment-descendants"]) == ("1", "0")


def test_comment_header_is_summary(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    text = client.get(post.url_path).text

    assert (
        '<details class="comment-itself" open>\n'
        '  <summary class="comment-header"><span class="comment-toggle" aria-hidden="true"></span>'
    ) in text


def test_comment_time_links_to_comment(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert f'<a class="time-link" href="{post.url_path}#comment-a"><time datetime=' in section


def test_collapsed_count_copy(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    # a > a1; b > b1, b2 > b2x
    comment_service.thread.return_value = _thread(
        [
            _comment(1, "a"),
            _comment(2, "a1", 1),
            _comment(3, "b"),
            _comment(4, "b1", 3),
            _comment(5, "b2", 3),
            _comment(6, "b2x", 5),
        ]
    )

    section = _section(client.get(post.url_path).text)
    a = section[section.index('id="comment-a"') : section.index('id="comment-a1"')]
    a1 = section[section.index('id="comment-a1"') : section.index('id="comment-b"')]
    b = section[section.index('id="comment-b"') : section.index('id="comment-b1"')]

    assert '<span class="comment-collapsed-count">1 reply</span></summary>' in a
    assert "comment-collapsed-count" not in a1
    assert '<span class="comment-collapsed-count">3 replies</span></summary>' in b


def test_thread_controls_hidden_without_js(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    controls = (
        '<div class="comment-tree-controls" hidden>'
        '<button type="button" data-tree-action="expand">Expand all</button> '
        '<button type="button" data-tree-action="collapse-replies">Collapse replies</button>'
        "</div>"
    )
    # after the comment count, in its row
    start = section.index('<div class="comments-heading">')
    heading = section[start : section.index('<p class="comments-concealed"')]
    assert heading.index("</h2>") < heading.index(controls)


def test_thread_controls_without_comments(client: TestClient, post: Post) -> None:
    # for a first comment added with htmx
    section = _section(client.get(post.url_path).text)

    assert '<div class="comment-tree-controls" hidden>' in section
    assert '<ol class="comment-tree">' not in section


def test_replies_rail_class(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = _thread(_chain(8))

    section = _section(client.get(post.url_path).text)

    assert re.findall(r'<ol class="(comment-tree-replies[^"]*)">', section) == [
        f"comment-tree-replies rail-{k}" for k in (1, 2, 3, 4, 5, 0, 1)
    ]


def test_hidden_placeholder_collapsible(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    gone = _removed(_comment(1, "a", text_html="<p>secret</p>"))
    reply = _comment(2, "a1", 1)
    roots = build_tree([gone, reply], {1: None, 2: "<p>x</p>"})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    section = _section(client.get(post.url_path).text)
    article = section[section.index('id="comment-a"') : section.index('id="comment-a1"')]
    summary = article[article.index("<summary") : article.index("</summary>")]

    assert '<details class="comment-itself" open>' in article
    assert '<span class="comment-author">[removed]</span>' in summary
    assert '<span class="comment-collapsed-count">1 reply</span>' in summary


def test_removed_label_after_header(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = Viewer(
        id=9, username="Helper", is_admin=False, grants=frozenset({Grant.COMMENT_REMOVE}), ban=None
    )
    _log_in(client, auth, holder)
    comment_service.thread.return_value = _thread([_removed(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert section.index("</summary>") < section.index('class="removed-label"')


def test_comment_text_is_html(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = _thread(
        [_comment(1, "a", text_html="<p><strong>x</strong></p>")]
    )

    text = client.get(post.url_path).text

    assert '<div class="comment-text" hx-ignore><p><strong>x</strong></p></div>' in text


def test_user_text_ignored_by_htmx(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    thread = _thread([_comment(1, "a")])
    comment_service.thread.return_value = Thread("<p>Hi</p>", thread.tokens, thread.count)

    text = client.get(post.url_path).text

    assert '<div class="post-text" hx-ignore>' in text
    assert '<div class="comment-text" hx-ignore>' in text


def test_comment_header(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment = _comment(1, "a")
    comment.tags = ["spoilers.frieren", "joke"]
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    # user pages 404 when logged out
    assert '<span class="comment-author">Commenter</span>' in section
    assert 'datetime="2026-10-18T13:00:00+00:00"' in section
    assert "<li>spoilers.frieren</li><li>joke</li>" in section


def test_comment_author_linked_logged_in(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert '<a class="comment-author" href="/user/Commenter">Commenter</a>' in section


@pytest.mark.parametrize(
    ("count", "heading"), [(0, "0 comments"), (1, "1 comment"), (2, "2 comments")]
)
def test_count_heading(
    client: TestClient, comment_service: MagicMock, post: Post, count: int, heading: str
) -> None:
    comment_service.thread.return_value = Thread(None, [], count)

    assert f'<h2 data-comment-count="{count}">{heading}</h2>' in client.get(post.url_path).text


def test_new_count_heading(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = Thread(None, [], 24, new_count=3)

    assert (
        '<h2 data-comment-count="24" data-comment-new="3">24 comments (3 new)</h2>'
        in client.get(post.url_path).text
    )


def test_new_comment_marked(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comments = [_comment(1, "a"), _comment(2, "b")]
    roots = build_tree(comments, {c.id: c.text_html or "" for c in comments})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots, new={2}), 2, new_count=1)

    text = client.get(post.url_path).text

    assert '<article id="comment-a" class="comment" ' in text
    assert '<article id="comment-b" class="comment comment-new" ' in text
    b = text[text.index('id="comment-b"') :]
    summary = b[: b.index("</summary>")]
    assert '<span class="comment-new-label">new</span>' in summary
    assert text.count('class="comment-new-label"') == 1


def test_collapsed_comment_closed(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comments = [_comment(1, "a"), _comment(2, "b")]
    roots = build_tree(comments, {c.id: c.text_html or "" for c in comments})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots, collapsed={2}), 2)

    text = client.get(post.url_path).text

    a = text[text.index('id="comment-a"') : text.index('id="comment-b"')]
    b = text[text.index('id="comment-b"') :]
    assert '<details class="comment-itself" open>' in a
    assert '<details class="comment-itself">' in b[: b.index("</summary>")]


def test_logged_out_has_no_forms(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert "<form" not in section
    assert "comment-reply" not in section
    assert "log in" not in section.lower()


def test_logged_in_forms(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a"), _comment(2, "a1", 1)])

    section = _section(client.get(post.url_path).text)

    assert section.count('method="post" action="/~anime/abc123/comments#') == 3
    assert 'action="/~anime/abc123/comments#text-post"' in section
    assert 'action="/~anime/abc123/comments#comment-a1"' in section
    assert section.count('<details class="comment-reply" name="actions-') == 2
    assert section.count('name="parent"') == 2
    assert '<input type="hidden" name="parent" value="a">' in section
    assert '<input type="hidden" name="parent" value="a1">' in section
    # the top-level form comes after the tree
    assert section.rindex("<form") > section.rindex("</ol>")


def test_form_ids_unique(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a"), _comment(2, "b")])

    page = _parse(client.get(post.url_path).text)

    assert [id for id, n in Counter(page.ids).items() if n > 1] == []
    assert {"text-post", "text-a", "text-b", "tags-hint-a"} <= set(page.ids)
    assert {"comment-form-post", "comment-form-a", "comment-form-b"} <= set(page.ids)


def test_comment_and_reply_forms_absent_for_banned(
    client: TestClient, comment_service: MagicMock, post: Post, banned: Viewer
) -> None:
    own = _comment(2, "own123")
    own.user_id = banned.id
    own.user = User(id=banned.id, username=banned.username)
    comment_service.thread.return_value = _thread([_comment(1, "a"), own])

    text = client.get(post.url_path).text

    assert "comment-form" not in text
    # their own comment keeps its edit control
    assert '<details class="edit-control" name="actions-own123">' in text


def test_form_labels_and_hints_match_fields(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert 'for="text-a"' in section
    assert 'for="tags-a"' in section
    assert 'aria-describedby="tags-hint-a"' in section


def test_reply_to_link_past_cap(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = _thread(_chain(102))

    text = client.get(post.url_path).text

    assert _parse(text).comments["comment-c101"]["data-comment-depth"] == "100"
    article = text[text.index('id="comment-c101"') :]
    assert article.index(
        '<a class="comment-reply-to" href="#comment-c100">Reply to Commenter</a>'
    ) < article.index("</article>")
    assert 'class="comment-reply-to"' not in text[: text.index('id="comment-c101"')]


def test_deep_chain_renders(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = _thread(_chain(2000))

    response = client.get(post.url_path)

    assert response.status_code == 200
    assert len(_parse(response.text).comments) == 2000


def test_comment_logged_out_redirects(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    response = client.post(COMMENTS_URL, data={"text": "Hi"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    comment_service.submit.assert_not_awaited()


def test_comment_unknown_post(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post(COMMENTS_URL, data={"text": "Hi"})

    assert response.status_code == 404
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.submit.assert_not_awaited()


def test_comment_top_level(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = _comment(1, "k3x9qa")

    # the group in the URL is ignored: the post is found by slug
    response = client.post(
        "/~manga/abc123/comments", data={"text": "Hi", "tags": "a", "parent": ""}
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    comment_service.submit.assert_awaited_once_with(
        actor=logged_in, post=post, parent_slug=None, text="Hi", tags="a"
    )


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_comment_banned(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    banned: Viewer,
    headers: dict[str, str],
) -> None:
    comment_service.submit.side_effect = Banned

    response = client.post(COMMENTS_URL, data={"text": "Hi", "parent": "k3x9qa"}, headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_comment_missing_fields(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = _comment(1, "k3x9qa")

    client.post(COMMENTS_URL)

    comment_service.submit.assert_awaited_once_with(
        actor=logged_in, post=post, parent_slug=None, text="", tags=""
    )


def test_comment_reply_passes_parent(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = _comment(2, "m4y8rb", 1)

    client.post(COMMENTS_URL, data={"text": "Hi", "parent": "k3x9qa"})

    assert comment_service.submit.await_args is not None
    assert comment_service.submit.await_args.kwargs["parent_slug"] == "k3x9qa"


def test_comment_unknown_parent(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.side_effect = CommentNotFound("gone12")

    response = client.post(COMMENTS_URL, data={"text": "Hi", "parent": "gone12"})

    assert response.status_code == 404


def test_comment_invalid_top_level(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "k3x9qa")])
    comment_service.submit.side_effect = CommentInvalid(
        None, {"text": "x <b>", "tags": "a\nb"}, {"tags": "Tag error."}
    )

    response = client.post(COMMENTS_URL, data={"text": "x <b>", "tags": "A\nB"})

    assert response.status_code == 422
    post_service.record_visit.assert_not_awaited()
    comment_service.thread.assert_awaited_once_with(post, logged_in, None)
    section = _section(response.text)
    assert ">x &lt;b&gt;</textarea>" in section
    assert ">a\nb</textarea>" in section
    assert '<p class="form-error" id="tags-error-post">Tag error.</p>' in section
    assert 'aria-describedby="tags-hint-post tags-error-post"' in section
    # only the comments' .comment-itself details are open
    assert section.count('" open>') == section.count('<details class="comment-itself" open>')
    assert 'role="alert"' not in section
    # the reply form stays empty
    assert "tags-error-k3x9qa" not in section


def test_comment_invalid_reply(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "k3x9qa"), _comment(2, "m4y8rb")])
    comment_service.submit.side_effect = CommentInvalid(
        "k3x9qa", {"text": "", "tags": ""}, {"text": "Comments can't be blank."}
    )

    response = client.post(COMMENTS_URL, data={"text": "", "parent": "K3X9QA"})

    assert response.status_code == 422
    section = _section(response.text)
    # every comment's .comment-itself is open, plus the reply control
    assert section.count('" open>') == section.count('<details class="comment-itself" open>') + 1
    reply = section[section.index('id="comment-k3x9qa"') : section.index('id="comment-m4y8rb"')]
    assert '<details class="comment-reply" name="actions-k3x9qa" open>' in reply
    assert '<p class="form-error" id="text-error-k3x9qa">' in reply
    assert 'role="alert"' not in section
    # the top-level form stays empty
    assert "text-error-post" not in section


HTMX = {"HX-Request": "true"}


def test_comment_htmx_top_level_created(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = _comment(2, "c1")

    response = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == 201
    text = response.text
    page = _parse(text)
    assert list(page.comments) == ["comment-c1"]
    assert page.comments["comment-c1"]["data-comment-depth"] == "0"
    form = text[text.index('<form id="comment-form-post"') :]
    assert text.index('<article id="comment-c1"') < text.index('<form id="comment-form-post"')
    assert "></textarea>" in form[: form.index("</textarea>") + len("</textarea>")]
    assert 'name="parent"' not in form
    assert "<html" not in text
    assert "<section" not in text
    comment_service.thread.assert_not_awaited()


def test_comment_htmx_reply_created(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = _comment(2, "c2", 1)

    response = client.post(COMMENTS_URL, data={"text": "Hi", "parent": "C1"}, headers=HTMX)

    assert response.status_code == 201
    page = _parse(response.text)
    assert list(page.comments) == ["comment-c2"]
    # depth 0 whatever the comment's place in the tree; the next page load renders it there
    assert page.comments["comment-c2"]["data-comment-depth"] == "0"
    assert "comment-reply-to" not in response.text
    form = response.text[response.text.rindex("<form") :]
    assert form.startswith('<form id="comment-form-c1"')
    assert '<input type="hidden" name="parent" value="c1">' in form
    comment_service.thread.assert_not_awaited()


def test_comment_htmx_created_has_reply_form(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = _comment(1, "c1")

    text = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX).text

    item = text[text.index('<li class="comment-tree-item">') : text.index("</li>")]
    assert '<details class="comment-reply" name="actions-c1">' in item
    assert '<form id="comment-form-c1"' in item


def test_comment_htmx_invalid_returns_form(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.side_effect = CommentInvalid(
        "c1", {"text": "x <b>", "tags": ""}, {"text": "Too long."}
    )

    response = client.post(COMMENTS_URL, data={"text": "x <b>", "parent": "c1"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="comment-form-c1"')
    assert ">x &lt;b&gt;</textarea>" in response.text
    assert '<p class="form-error" id="text-error-c1">Too long.</p>' in response.text
    assert "<section" not in response.text
    comment_service.thread.assert_not_awaited()


def test_comment_htmx_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    response = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers
    comment_service.submit.assert_not_awaited()


def test_comment_htmx_unknown_post(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == 404
    comment_service.submit.assert_not_awaited()


def test_comment_forms_use_htmx(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a"), _comment(2, "a1", 1)])

    section = _section(client.get(post.url_path).text)

    # the others are the comments' Report forms
    assert section.count('class="comment-form"') == 3
    assert section.count(f'hx-post="{COMMENTS_URL}" hx-target="this"') == 3
    assert section.count('hx-status:201="swap:none"') == 3


DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
DELETE_URL = f"{COMMENTS_URL}/k3x9qa/delete"


def _admin(client: TestClient, auth: MagicMock) -> Viewer:
    client.cookies.set("session", "token")
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    auth.current_user.return_value = admin
    return admin


def test_delete_comment_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    response = client.post(DELETE_URL)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    comment_service.delete_comment.assert_not_awaited()


def test_delete_comment(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.delete_comment.return_value = _comment(1, "k3x9qa")

    response = client.post("/~manga/abc123/comments/K3X9QA/delete")

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.delete_comment.assert_awaited_once_with(
        actor=logged_in, post=post, slug="K3X9QA"
    )


def test_delete_comment_unknown_post(
    client: TestClient, comment_service: MagicMock, logged_in: Viewer
) -> None:
    assert client.post(DELETE_URL).status_code == 404
    comment_service.delete_comment.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "status_code"), [(NotCommentAuthor("k3x9qa"), 403), (CommentNotFound("k3x9qa"), 404)]
)
def test_delete_comment_not_author(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    error: Exception,
    status_code: int,
) -> None:
    comment_service.delete_comment.side_effect = error

    assert client.post(DELETE_URL).status_code == status_code


def test_deleted_comment_placeholder(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = _comment(1, "a", text_html="<p>secret</p>")
    gone.deleted_at = DELETED_AT
    gone.tags = ["secret-tag"]
    reply = _comment(2, "a1", 1)
    roots = build_tree([gone, reply], {1: None, 2: "<p>x</p>"})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    section = _section(client.get(post.url_path).text)
    article = section[: section.index('id="comment-a1"')]

    assert '<span class="comment-author">[deleted]</span>' in article
    assert '<div class="comment-text">[deleted]</div>' in article
    assert "secret" not in section
    assert "Commenter" not in article
    assert 'datetime="2026-10-18T13:00:00+00:00"' in article
    assert "deleted-visible" not in section
    # replies to a deleted comment are refused
    assert 'name="parent" value="a"' not in section
    assert 'name="parent" value="a1"' in section


def test_deleted_comment_reply_to_label(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    chain = _chain(102)
    chain[100].deleted_at = DELETED_AT
    text_html: dict[int, str | None] = {c.id: "<p>x</p>" for c in chain}
    text_html[100] = None
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree(chain, text_html)), 0
    )

    text = client.get(post.url_path).text

    assert '<a class="comment-reply-to" href="#comment-c100">Reply to [deleted]</a>' in text


def test_deleted_comment_admin_outline(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    gone = _comment(1, "a", text_html="<p>secret</p>")
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([gone])

    section = _section(client.get(post.url_path).text)

    assert 'class="comment deleted-visible"' in section
    assert "Deleted · purges Nov 19" in section
    assert "<p>secret</p>" in section
    assert '<a class="comment-author" href="/user/Commenter">Commenter</a>' in section
    # admins can't reply to deleted comments either
    assert 'name="parent" value="a"' not in section


def _admin_deleted_comment(*, admin: bool = True) -> Comment:
    comment = _comment(1, "a", text_html="<p>secret</p>")
    comment.user_id = AUTHOR.id
    comment.tags = ["secret-tag"]
    comment.deleted_at = DELETED_AT
    comment.admin_deleted = admin
    return comment


def _hidden_thread(comment: Comment) -> Thread:
    # the service keeps a hidden comment whose notice the viewer sees
    return Thread(None, flatten_tree(build_tree([comment], {comment.id: None})), 0)


def _log_in(client: TestClient, auth: MagicMock, viewer: Viewer) -> Viewer:
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    return viewer


def test_admin_deleted_comment_notice_author(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in(client, auth, AUTHOR_VIEWER)
    comment_service.thread.return_value = _hidden_thread(_admin_deleted_comment())

    section = _section(client.get(post.url_path).text)

    assert (
        '<p class="deleted-label">Deleted by an admin '
        '<a class="appeal-link" href="/messages/appeal/abc123/a">Appeal</a></p>'
    ) in section
    assert '<div class="comment-text">[deleted]</div>' in section
    assert "secret" not in section


def test_admin_deleted_comment_notice_admin(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    comment_service.thread.return_value = _thread([_admin_deleted_comment()])

    section = _section(client.get(post.url_path).text)

    assert '<p class="deleted-label">Deleted by an admin · purges Nov 19</p>' in section
    assert "<p>secret</p>" in section
    assert "appeal-link" not in section


def test_admin_deleted_comment_notice_remove_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = Viewer(
        id=9, username="Helper", is_admin=False, grants=frozenset({Grant.COMMENT_REMOVE}), ban=None
    )
    _log_in(client, auth, holder)
    comment_service.thread.return_value = _hidden_thread(_admin_deleted_comment())

    section = _section(client.get(post.url_path).text)

    assert '<p class="deleted-label">Deleted by an admin</p>' in section
    assert "appeal-link" not in section
    assert "secret" not in section


@pytest.mark.parametrize(
    "grants",
    [(), (Grant.COMMENT_LOCK,), (Grant.POST_REMOVE,)],
    ids=["member", "lock", "other_remove"],
)
def test_admin_deleted_comment_notice_other_viewer(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    viewer = Viewer(id=9, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    _log_in(client, auth, viewer)
    # a reply keeps the placeholder in the tree for this viewer
    gone = _admin_deleted_comment()
    reply = _comment(2, "a1", 1)
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone, reply], {1: None, 2: "<p>x</p>"})), 1
    )

    section = _section(client.get(post.url_path).text)

    assert '<div class="comment-text">[deleted]</div>' in section
    assert "deleted-label" not in section
    assert "appeal-link" not in section


def test_admin_deleted_comment_notice_author_deletion(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in(client, auth, AUTHOR_VIEWER)
    comment_service.thread.return_value = _hidden_thread(_admin_deleted_comment(admin=False))

    section = _section(client.get(post.url_path).text)

    assert "deleted-label" not in section
    assert "appeal-link" not in section


REMOVER = User(id=5, username="ModName")


def _removed(comment: Comment, *, reason: str | None = "off topic") -> Comment:
    comment.removed_at = DELETED_AT
    comment.removed_by_id = REMOVER.id
    comment.removed_by = REMOVER
    comment.removal_reason = reason
    return comment


def test_removed_comment_placeholder(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = _removed(_comment(1, "a", text_html="<p>secret</p>"))
    gone.tags = ["secret-tag"]
    reply = _comment(2, "a1", 1)
    roots = build_tree([gone, reply], {1: None, 2: "<p>x</p>"})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    section = _section(client.get(post.url_path).text)
    article = section[: section.index('id="comment-a1"')]

    assert '<span class="comment-author">[removed]</span>' in article
    assert '<div class="comment-text">[removed]</div>' in article
    assert "secret" not in section
    assert "off topic" not in section
    assert "ModName" not in section
    assert "Commenter" not in article
    # the reply is still shown, and only the hidden comment can't be replied to
    assert 'id="comment-a1"' in section
    assert 'name="parent" value="a"' not in section
    assert 'name="parent" value="a1"' in section


def test_removed_comment_reply_to_label(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    chain = _chain(102)
    _removed(chain[100])
    text_html: dict[int, str | None] = {c.id: "<p>x</p>" for c in chain}
    text_html[100] = None
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree(chain, text_html)), 0
    )

    text = client.get(post.url_path).text

    assert '<a class="comment-reply-to" href="#comment-c100">Reply to [removed]</a>' in text


def test_removed_comment_author_sees_notice(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = AUTHOR_VIEWER
    comment = _removed(_comment(1, "a"))
    comment.user_id = AUTHOR.id
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert (
        '<p class="removed-label">Removed by a moderator '
        '<a class="appeal-link" href="/messages/appeal/abc123/a">Appeal</a></p>'
    ) in section
    assert "ModName" not in section
    assert "off topic" not in section
    # the author can still reply to their removed comment
    assert 'name="parent" value="a"' in section


def test_removed_comment_holder_no_appeal_link(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = Viewer(
        id=9, username="Helper", is_admin=False, grants=frozenset({Grant.COMMENT_REMOVE}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = holder
    comment = _removed(_comment(1, "a"))
    comment.user_id = AUTHOR.id
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert "removed-label" in section
    assert "appeal-link" not in section


def test_comment_author_no_appeal_link_when_not_removed(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = AUTHOR_VIEWER
    comment = _comment(1, "a")
    comment.user_id = AUTHOR.id
    comment_service.thread.return_value = _thread([comment])

    assert "appeal-link" not in _section(client.get(post.url_path).text)


def test_removed_deleted_comment_admin_author_no_appeal_link(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = admin
    comment = _removed(_comment(1, "a"))
    comment.user_id = admin.id
    comment.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert "removed-label" in section
    assert "appeal-link" not in section


def test_removed_comment_holder_sees_remover(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = Viewer(
        id=9, username="Helper", is_admin=False, grants=frozenset({Grant.COMMENT_REMOVE}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = holder
    comment_service.thread.return_value = _thread([_removed(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert '<p class="removed-label">Removed by ModName: off topic</p>' in section


def test_deleted_user_author(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    chain = _chain(102)
    for comment in chain:
        comment.user = User(id=8, username=None, deleted_at=DELETED_AT)
    comment_service.thread.return_value = _thread(chain)

    section = _section(client.get(post.url_path).text)

    assert '<span class="comment-author">[deleted]</span>' in section
    assert "Reply to [deleted]<" in section
    assert 'href="/user/' not in section
    _admin(client, auth)
    section = _section(client.get(post.url_path).text)
    assert '<span class="comment-author">[deleted user]</span>' in section
    assert "Reply to [deleted user]<" in section
    assert 'href="/user/' not in section


@pytest.mark.parametrize(("user_id", "shown"), [(8, True), (9, False)])
def test_comment_delete_control_only_for_author(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    user_id: int,
    shown: bool,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=user_id, username="Someone", is_admin=False, grants=frozenset(), ban=None
    )
    comment = _comment(1, "a")
    comment.user_id = 8
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert ('action="/~anime/abc123/comments/a/delete"' in section) is shown
    assert ("Delete this comment" in section) is shown
    # one group per comment: opening one control closes the other
    assert ('<details class="delete-control" name="actions-a">' in section) is shown
    assert '<details class="comment-reply" name="actions-a">' in section


def test_deleted_post_has_no_reply_forms(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    post.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    # the comment's own Report form stays
    assert "comment-form" not in section
    assert "comment-reply" not in section


def test_deleted_post_comment_delete_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = AUTHOR_VIEWER
    post.deleted_at = DELETED_AT
    comment = _comment(1, "a")
    comment.user_id = AUTHOR.id
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    # the comment's author can still delete it; only new comments are refused
    assert 'action="/~anime/abc123/comments/a/delete"' in section
    assert "Delete this comment" in section
    assert "comment-reply" not in section


def test_delete_comment_on_deleted_post(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    post.deleted_at = DELETED_AT
    comment_service.delete_comment.return_value = _comment(1, "k3x9qa")

    response = client.post(DELETE_URL)

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123#comment-k3x9qa"
    comment_service.delete_comment.assert_awaited_once_with(
        actor=logged_in, post=post, slug="k3x9qa"
    )


EDIT_URL = f"{COMMENTS_URL}/k3x9qa/edit"


def _own(comment: Comment, viewer: Viewer) -> Comment:
    comment.user_id = viewer.id
    comment.user = User(id=viewer.id, username=viewer.username)
    return comment


def test_edit_comment_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    response = client.post(EDIT_URL, data={"text": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    comment_service.edit_comment.assert_not_awaited()


def test_edit_comment(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.edit_comment.return_value = _own(_comment(1, "k3x9qa"), logged_in)

    # the group in the URL is ignored: the post is found by slug
    response = client.post(
        "/~manga/abc123/comments/K3X9QA/edit", data={"text": "words", "tags": "a"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.edit_comment.assert_awaited_once_with(
        actor=logged_in, post=post, slug="K3X9QA", text="words", tags="a"
    )


def test_edit_comment_htmx_swaps_comment(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment = _own(_comment(1, "k3x9qa", text_html="<p>new words</p>"), logged_in)
    comment.edited_at = datetime(2026, 10, 18, 14, 0, tzinfo=UTC)
    comment_service.edit_comment.return_value = comment

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<details class="comment-itself" open>')
    assert "<p>new words</p>" in response.text
    assert '(edited <a class="time-link" href="' in response.text
    # the comment's own controls come back with it, filled with the saved values
    assert 'id="edit-form-k3x9qa"' in response.text
    assert 'id="comment-form-k3x9qa"' in response.text
    assert "<article" not in response.text
    assert "comment-tree-item" not in response.text
    comment_service.thread.assert_not_awaited()


def test_comment_edited_partial_reads_post_tags(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    post.tags = ["spoiler.frieren"]
    comment = _own(_comment(1, "k3x9qa", text_html="<p>new words</p>"), logged_in)
    comment.tags = ["spoiler.oshi no ko"]
    comment_service.edit_comment.return_value = comment

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert '<li class="tag-spoiler">spoiler.oshi no ko</li>' in response.text
    # the viewer wrote the comment
    assert 'class="concealed' not in response.text


def test_edit_removed_comment_htmx_has_appeal_link(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment = _removed(_own(_comment(1, "k3x9qa", text_html="<p>new words</p>"), logged_in))
    comment_service.edit_comment.return_value = comment

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert (
        '<p class="removed-label">Removed by a moderator '
        '<a class="appeal-link" href="/messages/appeal/abc123/k3x9qa">Appeal</a></p>'
    ) in response.text


def test_edit_comment_unknown_post(
    client: TestClient, comment_service: MagicMock, logged_in: Viewer
) -> None:
    assert client.post(EDIT_URL, data={"text": "x"}).status_code == 404
    comment_service.edit_comment.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "status_code"), [(NotCommentAuthor("k3x9qa"), 403), (CommentNotFound("k3x9qa"), 404)]
)
def test_edit_comment_refused(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    error: Exception,
    status_code: int,
) -> None:
    comment_service.edit_comment.side_effect = error

    assert client.post(EDIT_URL, data={"text": "x"}).status_code == status_code


def test_edit_comment_invalid_htmx(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.edit_comment.side_effect = CommentEditInvalid(
        "k3x9qa", {"text": "", "tags": "a"}, {"text": "Comments can't be blank."}
    )

    response = client.post(EDIT_URL, data={"text": " ", "tags": "a"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="edit-form-k3x9qa"')
    assert 'action="/~anime/abc123/comments/k3x9qa/edit#edit-form-k3x9qa"' in response.text
    assert '<p class="form-error" id="edit-text-error-k3x9qa">' in response.text
    assert ">a</textarea>" in response.text
    comment_service.thread.assert_not_awaited()


def test_edit_comment_invalid_no_js(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread(
        [_own(_comment(1, "k3x9qa"), logged_in), _own(_comment(2, "m4y8rb"), logged_in)]
    )
    comment_service.edit_comment.side_effect = CommentEditInvalid(
        "k3x9qa", {"text": "typed", "tags": ""}, {"text": "Too long."}
    )

    response = client.post(EDIT_URL, data={"text": "typed"})

    assert response.status_code == 422
    section = _section(response.text)
    assert '<details class="edit-control" name="actions-k3x9qa" open>' in section
    assert '<details class="edit-control" name="actions-m4y8rb">' in section
    assert ">typed</textarea>" in section
    assert "Too long." in section


@pytest.mark.parametrize(("user_id", "shown"), [(8, True), (7, False)])
def test_comment_edit_control_author_only(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    user_id: int,
    shown: bool,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=user_id, username="Someone", is_admin=False, grants=frozenset(), ban=None
    )
    comment = _comment(1, "a")
    comment.user_id = 8
    comment.tags = ["x", "y"]
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert ('action="/~anime/abc123/comments/a/edit#edit-form-a"' in section) is shown
    assert ('<details class="edit-control" name="actions-a">' in section) is shown
    if shown:
        assert ">x\ny</textarea>" in section


def test_comment_edit_control_hidden_when_deleted(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment = _own(_comment(1, "a"), logged_in)
    comment.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    comment_service.thread.return_value = _thread([comment])

    assert "edit-control" not in _section(client.get(post.url_path).text)


def test_comment_edited_marker(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment = _comment(1, "a")
    comment.edited_at = datetime(2026, 10, 18, 14, 0, tzinfo=UTC)
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert (
        f'<span class="edited">(edited <a class="time-link" href="{post.url_path}#comment-a">'
        '<time datetime="2026-10-18T14:00:00+00:00"'
    ) in section


def test_comment_edited_marker_hidden_on_placeholder(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    gone = _comment(1, "a", text_html="<p>secret</p>")
    gone.edited_at = datetime(2026, 10, 18, 14, 0, tzinfo=UTC)
    gone.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    reply = _comment(2, "b", 1)
    roots = build_tree([gone, reply], {1: None, 2: "<p>x</p>"})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    assert "(edited" not in _section(client.get(post.url_path).text)


def test_comment_versions(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comments = [_comment(1, "a"), _comment(2, "b")]
    edit = CommentEdit(
        comment_id=1, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    roots = build_tree(comments, {1: "<p>x</p>", 2: "<p>x</p>"}, {1: [edit]})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 2)

    page = client.get(post.url_path).text
    first = page[page.index('id="comment-a"') : page.index('id="comment-b"')]
    second = page[page.index('id="comment-b"') :]

    assert '<details class="edit-versions" name="mod-a">' in first
    assert '<pre class="markdown-source">old words</pre>' in first
    assert "edit-versions" not in second


def test_comment_edited_partial_has_no_versions(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    # versions show to admins on page loads; the swapped-in comment has none
    comment_service.edit_comment.return_value = _own(_comment(1, "k3x9qa"), logged_in)

    response = client.post(EDIT_URL, data={"text": "x"}, headers=HTMX)

    assert "edit-versions" not in response.text


def test_deleted_comment_versions_admin(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    gone = _comment(1, "a")
    gone.user_id = 1
    gone.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    edit = CommentEdit(
        comment_id=1, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    roots = build_tree([gone], {1: "<p>x</p>"}, {1: [edit]})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)

    section = _section(client.get(post.url_path).text)

    # an action row with the versions alone: no edit, delete or reply on a deleted comment
    assert '<div class="actions">' in section
    assert '<details class="edit-versions" name="mod-a">' in section
    assert "edit-control" not in section
    assert "delete-control" not in section
    assert 'class="comment-reply"' not in section


SOURCE_URL = f"{COMMENTS_URL}/K3X9QA/source"


def test_comment_source_htmx(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    comment_service.comment_source.return_value = "**hi**"

    response = client.get("/~manga/abc123/comments/K3X9QA/source", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == '<pre class="markdown-source">**hi**</pre>'
    assert response.headers["vary"] == "HX-Request"
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.comment_source.assert_awaited_once_with(post, "K3X9QA", None)


def test_comment_source_page(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.comment_source.return_value = "**hi**"

    response = client.get(SOURCE_URL)

    assert "<title>Source - endless.moe</title>" in response.text
    assert f'<a href="{post.url_path}#comment-k3x9qa">Back</a>' in response.text


def test_comment_source_unknown_post(client: TestClient, comment_service: MagicMock) -> None:
    assert client.get(SOURCE_URL).status_code == 404
    comment_service.comment_source.assert_not_awaited()


def test_comment_source_not_found(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.comment_source.side_effect = CommentNotFound("K3X9QA")

    assert client.get(SOURCE_URL).status_code == 404


def test_comment_source_admin(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    comment_service.comment_source.return_value = "x"

    client.get(SOURCE_URL, headers=HTMX)

    comment_service.comment_source.assert_awaited_once_with(post, "K3X9QA", admin)


def test_comment_source_escapes(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.comment_source.return_value = "<script>x</script>"

    response = client.get(SOURCE_URL, headers=HTMX)

    assert "&lt;script&gt;x&lt;/script&gt;" in response.text
    assert "<script>x" not in response.text


def test_comment_source_control_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert (
        '<details class="source-control" name="actions-a" hx-get="/~anime/abc123/comments/a/source"'
        in section
    )


def _placeholder_section(client: TestClient, comment_service: MagicMock, post: Post) -> str:
    gone = _comment(1, "a", text_html="<p>secret</p>")
    gone.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    reply = _comment(2, "b", 1)
    roots = build_tree([gone, reply], {1: None, 2: "<p>x</p>"})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)
    page = client.get(post.url_path).text
    return page[page.index('id="comment-a"') : page.index('id="comment-b"')]


def test_comment_source_control_absent_on_placeholder(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    assert "source-control" not in _placeholder_section(client, comment_service, post)


def test_comment_permalink(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)
    actions = section[section.index('<div class="actions">') :]

    link = '<a class="permalink" href="/~anime/abc123/ngnl_season_2_announced#comment-a">Link</a>'
    # first in the row
    lines = [line.strip() for line in actions.splitlines()[1:] if line.strip()]
    assert lines[0] == link


def test_comment_permalink_absent_on_placeholder(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    section = _placeholder_section(client, comment_service, post)

    assert "permalink" not in section
    assert '<div class="actions">' not in section


def test_comment_edited_partial_has_permalink_and_source(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.edit_comment.return_value = _own(_comment(1, "k3x9qa"), logged_in)

    response = client.post(EDIT_URL, data={"text": "x"}, headers=HTMX)

    assert 'class="permalink" href="/~anime/abc123/ngnl_season_2_announced#comment-k3x9qa"' in (
        response.text
    )
    assert 'hx-get="/~anime/abc123/comments/k3x9qa/source"' in response.text


def _preview_body(html: str, field_id: str) -> str:
    marker = f'id="{field_id}-preview-body" hx-ignore>'
    start = html.index(marker) + len(marker)
    return html[start : html.index("</div>", start)]


def test_comment_forms_have_preview(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert _preview_body(section, "text-post") == ""
    assert _preview_body(section, "text-a") == ""


def test_comment_edit_preview_fetched_on_open(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    # the stored HTML has the comment's element ids; a copy in the preview would repeat them
    comment_service.thread.return_value = _thread(
        [_own(_comment(1, "a", text_html="<p>stored</p>"), logged_in)]
    )

    section = _section(client.get(post.url_path).text)

    assert _preview_body(section, "edit-text-a") == ""
    assert "from:'closest details'" in section


@pytest.mark.parametrize("headers", [HTMX, {}])
def test_comment_invalid_preview(
    client: TestClient,
    comment_service: MagicMock,
    preview_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    headers: dict[str, str],
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "c1")])
    comment_service.submit.side_effect = CommentInvalid(
        "c1", {"text": "typed", "tags": ""}, {"tags": "Bad."}
    )
    preview_service.form_preview.return_value = "<p>typed</p>"

    response = client.post(COMMENTS_URL, data={"text": "typed", "parent": "c1"}, headers=headers)

    assert response.status_code == 422
    assert _preview_body(response.text, "text-c1") == "<p>typed</p>"
    preview_service.form_preview.assert_awaited_once_with("typed")


@pytest.mark.parametrize("headers", [HTMX, {}])
def test_comment_edit_invalid_preview(
    client: TestClient,
    comment_service: MagicMock,
    preview_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    headers: dict[str, str],
) -> None:
    comment_service.thread.return_value = _thread([_own(_comment(1, "k3x9qa"), logged_in)])
    comment_service.edit_comment.side_effect = CommentEditInvalid(
        "k3x9qa", {"text": "typed", "tags": ""}, {"tags": "Bad."}
    )
    preview_service.form_preview.return_value = "<p>typed</p>"

    response = client.post(EDIT_URL, data={"text": "typed"}, headers=headers)

    assert response.status_code == 422
    assert _preview_body(response.text, "edit-text-k3x9qa") == "<p>typed</p>"
    preview_service.form_preview.assert_awaited_once_with("typed")


# moderation: removal


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant) -> Viewer:
    holder = Viewer(id=9, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = holder
    return holder


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_comment(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    removed: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")

    response = client.post(f"/~manga/abc123/comments/K3X9QA/mod/{action}", data={"reason": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    post_service.post.assert_awaited_once_with("abc123")
    moderation_service.set_comment_removed.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="K3X9QA",
        removed=removed,
        reason="x",
        origin=Origin("testclient", "testclient"),
    )


def test_moderate_comment_htmx_visible(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment = _removed(_comment(1, "k3x9qa"), reason=None)
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX)

    comment_service.comment_html.assert_awaited_once_with(comment, holder)
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<details class="comment-itself" open>')
    assert '<p class="removed-label">Removed by ModName</p>' in response.text
    assert "<p>words</p>" in response.text
    assert "<summary>Restore</summary>" in response.text
    assert "post-log" not in response.text


@pytest.mark.parametrize(("post_tags", "gated"), [(["spoiler.frieren"], False), ([], True)])
def test_moderate_comment_htmx_reads_post_tags(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    post_tags: list[str],
    gated: bool,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    post.tags = post_tags
    comment = _removed(_comment(1, "k3x9qa"), reason=None)
    comment.tags = ["spoiler.frieren"]
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX)

    assert response.status_code == 200
    assert ('<details class="concealed">' in response.text) is gated


def test_moderate_comment_htmx_hidden_admin_deleted(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # the service is mocked: a remove-grant holder restoring a removed comment that an admin
    # deleted since gets the placeholder with the notice
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    gone = _theirs(_comment(1, "k3x9qa", text_html="<p>words</p>"))
    gone.deleted_at = DELETED_AT
    gone.admin_deleted = True
    moderation_service.set_comment_removed.return_value = gone
    comment_service.comment_html.return_value = None

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/restore", headers=HTMX)

    assert '<p class="deleted-label">Deleted by an admin</p>' in response.text
    assert '<div class="comment-text">[deleted]</div>' in response.text
    assert "words" not in response.text
    assert "appeal-link" not in response.text


def test_moderate_comment_htmx_hidden(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # the services are mocked: an actor who can't see the removed comment, as a lock-holder
    # without the remove grant will be, gets the placeholder
    moderation_service.set_comment_removed.return_value = _removed(
        _comment(1, "k3x9qa", text_html="<p>words</p>")
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX)

    assert '<div class="comment-text">[removed]</div>' in response.text
    assert "words" not in response.text
    assert "off topic" not in response.text


@pytest.mark.parametrize("headers", [{}, HTMX])
@pytest.mark.parametrize(
    "origin", ["/mod/reports?after=abc123", "/mod/mail/cv2abc34", "/~anime?sort=new"]
)
def test_moderate_comment_origin(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    headers: dict[str, str],
    origin: str,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove",
        headers={**headers, "referer": f"http://testserver{origin}"},
    )

    # checked before the htmx fragment, which targets a comment only the post page has
    if headers:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == origin
        assert "hx-retarget" not in response.headers
    else:
        assert response.status_code == 303
        assert response.headers["location"] == origin


@pytest.mark.parametrize(
    ("back", "referer"),
    [
        ("", "http://testserver/~anime/abc123"),
        ("", "http://testserver/~anime/abc123/some_title"),
        ("", None),
        ("", "http://evil.example/mod/reports"),
        ("reports", "http://testserver/mod/reports"),
        ("mail-cv2abc34", None),
    ],
)
@pytest.mark.parametrize("headers", [{}, HTMX])
def test_moderate_comment_origin_default(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    back: str,
    referer: str | None,
    headers: dict[str, str],
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove",
        data={"back": back},
        headers={**headers, "referer": referer} if referer else headers,
    )

    if headers:
        assert response.status_code == 200
        assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    else:
        assert response.status_code == 303
        assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"


def test_moderate_comment_unknown_action(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/explode").status_code == 404
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_move_unknown(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    # only posts move
    _log_in_holder(client, auth, Grant.ALL)

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/move", data={"group": "manga"})

    assert response.status_code == 404
    assert moderation_service.mock_calls == []


def test_moderate_comment_logged_out(
    client: TestClient, moderation_service: MagicMock, post: Post
) -> None:
    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove")

    assert response.headers["location"] == "/login"
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_unknown_post(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove").status_code == 404
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_removed.side_effect = NotAllowed

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove").status_code == 403


def test_moderate_comment_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_removed.side_effect = ValueError("too long")

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove").status_code == 422


def test_comment_remove_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert '<details class="mod-control" name="mod-a">' in section
    assert "<summary>Remove</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/remove" hx-post="{COMMENTS_URL}/a/mod/remove"' in section
    assert 'maxlength="500" value="">' in section
    assert "reason-hint" not in section


def test_comment_restore_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment_service.thread.return_value = _thread([_removed(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert "<summary>Restore</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/restore"' in section


@pytest.mark.parametrize("grants", [(), (Grant.POST_REMOVE, Grant.POST_LOCK)])
def test_comment_remove_control_absent(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    assert "mod-control" not in _section(client.get(post.url_path).text)


def test_comment_remove_control_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    gone = _comment(1, "a")
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone], {1: None})), 0
    )

    assert "mod-control" not in _section(client.get(post.url_path).text)


# moderation: locking

LOCKED_AT = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)


def _locked(comment: Comment, *, reason: str | None = "heated") -> Comment:
    comment.locked_at = LOCKED_AT
    comment.lock_reason = reason
    return comment


def test_locked_post_member(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    post.locked_at = LOCKED_AT
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert '<p class="locked-label">Comments are locked.</p>' in section
    # the comment's own Report form stays
    assert "comment-form" not in section
    assert "comment-reply" not in section


def test_locked_post_logged_out(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    post.locked_at = LOCKED_AT

    assert "Comments are locked." in _section(client.get(post.url_path).text)


@pytest.mark.parametrize("grant", [Grant.POST_LOCK, Grant.ALL])
def test_locked_post_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post, grant: Grant
) -> None:
    _log_in_holder(client, auth, grant)
    post.locked_at = LOCKED_AT
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert "Comments are locked." in section
    assert 'id="comment-form-post"' in section
    assert 'name="parent" value="a"' in section


def test_unlocked_post_has_no_notice(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    assert "locked-label" not in _section(client.get(post.url_path).text)


def test_comment_locked_refused(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.side_effect = CommentsLocked("abc123")

    response = client.post(COMMENTS_URL, data={"text": "Hi"})

    assert response.status_code == 403


def test_comment_locked_refused_htmx(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.side_effect = CommentsLocked("k3x9qa")

    response = client.post(COMMENTS_URL, data={"text": "Hi", "parent": "k3x9qa"}, headers=HTMX)

    assert response.status_code == 403


def test_locked_comment_marker_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_locked(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert '<span class="locked-label">Locked: heated</span>' in section


def test_locked_comment_marker_no_reason(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_locked(_comment(1, "a"), reason=None)])

    assert '<span class="locked-label">Locked</span>' in _section(client.get(post.url_path).text)


def test_locked_comment_marker_on_hidden(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = _locked(_removed(_comment(1, "a", text_html="<p>secret</p>")))
    reply = _comment(2, "a1", 1)
    roots = build_tree([gone, reply], {1: None, 2: "<p>x</p>"})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    section = _section(client.get(post.url_path).text)

    assert '<span class="locked-label">Locked: heated</span>' in section
    assert "secret" not in section


def test_locked_comment_no_reply_for_member(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_locked(_comment(1, "a")), _comment(2, "a1", 1)])

    section = _section(client.get(post.url_path).text)

    assert 'name="parent" value="a"' not in section
    # its existing replies can still be replied to
    assert 'name="parent" value="a1"' in section
    assert 'id="comment-form-post"' in section


@pytest.mark.parametrize("grant", [Grant.COMMENT_LOCK, Grant.ALL])
def test_locked_comment_reply_for_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post, grant: Grant
) -> None:
    _log_in_holder(client, auth, grant)
    comment_service.thread.return_value = _thread([_locked(_comment(1, "a"))])

    assert 'name="parent" value="a"' in _section(client.get(post.url_path).text)


@pytest.mark.parametrize(("action", "locked"), [("lock", True), ("unlock", False)])
def test_moderate_comment_lock(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    locked: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    moderation_service.set_comment_locked.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/K3X9QA/mod/{action}", data={"reason": "heated"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    moderation_service.set_comment_locked.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="K3X9QA",
        locked=locked,
        reason="heated",
        origin=Origin("testclient", "testclient"),
    )
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_lock_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    moderation_service.set_comment_locked.return_value = _locked(_comment(1, "k3x9qa"))
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert '<span class="locked-label">Locked: heated</span>' in response.text
    assert "<p>words</p>" in response.text
    assert "<summary>Unlock</summary>" in response.text


def test_moderate_comment_lock_htmx_hidden(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    # a lock-holder without the remove grant locks a removed comment they can't see
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    moderation_service.set_comment_locked.return_value = _locked(
        _removed(_comment(1, "k3x9qa", text_html="<p>words</p>"))
    )
    comment_service.comment_html.return_value = None

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX)

    assert '<div class="comment-text">[removed]</div>' in response.text
    assert "words" not in response.text
    assert "Locked: heated" in response.text
    assert f'action="{COMMENTS_URL}/k3x9qa/mod/unlock"' in response.text


def test_moderate_comment_lock_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_locked.side_effect = NotAllowed

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock").status_code == 403


def test_moderate_comment_lock_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock, post: Post
) -> None:
    moderation_service.set_comment_locked.side_effect = ValueError("too long")

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock").status_code == 422


def test_comment_lock_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    section = _section(client.get(post.url_path).text)

    assert '<details class="mod-control" name="mod-a">' in section
    assert "<summary>Lock</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/lock" hx-post="{COMMENTS_URL}/a/mod/lock"' in section
    assert 'maxlength="500" value="" aria-describedby="lock-reason-hint-a">' in section
    assert (
        '<p class="form-hint" id="lock-reason-hint-a">Shown to everyone on the comment.</p>'
        in section
    )
    assert "mod/remove" not in section


def test_comment_unlock_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    comment_service.thread.return_value = _thread([_locked(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert "<summary>Unlock</summary>" in section
    assert f'action="{COMMENTS_URL}/a/mod/unlock"' in section
    # an unlock reason is only in the moderation log
    assert "reason-hint" not in section


def test_comment_lock_control_on_hidden_removed(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    gone = _removed(_comment(1, "a"))
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone], {1: None})), 0
    )

    section = _section(client.get(post.url_path).text)

    assert '<div class="comment-text">[removed]</div>' in section
    assert f'action="{COMMENTS_URL}/a/mod/lock"' in section
    assert "mod/restore" not in section


@pytest.mark.parametrize("grants", [(), (Grant.POST_LOCK, Grant.COMMENT_REMOVE)])
def test_comment_lock_control_absent(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    assert "mod/lock" not in _section(client.get(post.url_path).text)


def test_comment_lock_control_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    gone = _comment(1, "a")
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = Thread(
        None, flatten_tree(build_tree([gone], {1: None})), 0
    )

    assert "mod-control" not in _section(client.get(post.url_path).text)


# moderation: admin deletion


def _theirs(comment: Comment) -> Comment:
    comment.user_id = AUTHOR.id
    return comment


def test_moderate_comment_delete(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    moderation_service.admin_delete_comment.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/K3X9QA/mod/delete", data={"reason": "illegal"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    moderation_service.admin_delete_comment.assert_awaited_once_with(
        actor=admin,
        post=post,
        slug="K3X9QA",
        reason="illegal",
        origin=Origin("testclient", "testclient"),
    )
    moderation_service.set_comment_removed.assert_not_awaited()
    moderation_service.set_comment_locked.assert_not_awaited()


def test_moderate_comment_delete_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
) -> None:
    _admin(client, auth)
    gone = _theirs(_comment(1, "k3x9qa", text_html="<p>words</p>"))
    gone.deleted_at = DELETED_AT
    gone.admin_deleted = True
    moderation_service.admin_delete_comment.return_value = gone
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/delete", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    # the admin still sees it, with the deleted label and no controls left to act on it
    assert '<p class="deleted-label">Deleted by an admin · purges' in response.text
    assert "<p>words</p>" in response.text
    assert "mod/delete" not in response.text


@pytest.mark.parametrize(
    ("error", "code"),
    [(NotAllowed(), 403), (CommentNotFound("k3x9qa"), 404), (ValueError("too long"), 422)],
)
def test_moderate_comment_delete_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    post: Post,
    error: Exception,
    code: int,
) -> None:
    moderation_service.admin_delete_comment.side_effect = error

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/delete").status_code == code


def test_comment_admin_delete_control(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    comment_service.thread.return_value = _thread([_theirs(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert '<details class="delete-control admin-delete" name="mod-a">' in section
    assert "<p>This can't be undone.</p>" in section
    assert f'action="{COMMENTS_URL}/a/mod/delete" hx-post="{COMMENTS_URL}/a/mod/delete"' in section
    assert 'id="delete-reason-a" name="reason" type="text" maxlength="500"' in section
    assert '<button class="btn btn-danger" type="submit">Delete this comment</button>' in section


def test_comment_admin_delete_control_on_removed(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    comment_service.thread.return_value = _thread([_theirs(_removed(_comment(1, "a")))])

    assert f'action="{COMMENTS_URL}/a/mod/delete"' in _section(client.get(post.url_path).text)


def test_comment_admin_delete_control_absent_for_all_grant(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    comment_service.thread.return_value = _thread([_theirs(_comment(1, "a"))])

    section = _section(client.get(post.url_path).text)

    assert f"{COMMENTS_URL}/a/mod/remove" in section
    assert "mod/delete" not in section


def test_comment_admin_delete_control_absent_on_own(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    comment = _comment(1, "a")
    comment.user_id = admin.id
    comment_service.thread.return_value = _thread([comment])

    section = _section(client.get(post.url_path).text)

    assert "mod/delete" not in section
    # the author's own control
    assert f'action="{COMMENTS_URL}/a/delete"' in section


def test_comment_admin_delete_control_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    gone = _theirs(_comment(1, "a"))
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([gone])

    section = _section(client.get(post.url_path).text)

    assert "Deleted · purges" in section
    assert "mod/delete" not in section


# notes about users

NOTE_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
SPAM_NOTE = ModNoteSummary(2, "spam_warning", "Spam warning", "links to spam", NOTE_AT)


def _by(comment: Comment, user: User | Viewer) -> Comment:
    comment.user_id = user.id
    comment.user = user if isinstance(user, User) else User(id=user.id, username=user.username)
    return comment


def _actions(html: str, slug: str) -> str:
    start = html.index(f'<article id="comment-{slug}"')
    return html[start : html.index("</article>", start)]


def test_post_page_summaries_one_call(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post.user_id = 7
    authors = [User(id=8 + n, username=f"Author{n}") for n in range(50)]
    comment_service.thread.return_value = _thread(
        [_by(_comment(n, f"c{n}"), authors[n % 50]) for n in range(200)]
    )

    client.get(post.url_path)

    mod_note_service.summaries.assert_awaited_once_with(holder, {7} | {8 + n for n in range(50)})


def test_comment_note_badge_and_control(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    section = _actions(client.get(post.url_path).text, "k3x9qa")

    header = section[section.index('<summary class="comment-header">') : section.index("<time")]
    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot">' in header
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/Commenter"' in header
    assert '<span class="mod-note-badge-more">+1</span>' in header
    assert (
        '<details id="mod-note-control-comment-k3x9qa" class="mod-note-control"'
        ' name="mod-k3x9qa">' in section
    )
    assert 'hx-post="/mod/notes/Commenter"' in section
    assert 'hx-target="closest details"' in section
    assert '<input type="hidden" name="post" value="abc123">' in section
    assert '<input type="hidden" name="comment" value="k3x9qa">' in section


MOD_MENU = '<details class="comment-mod-menu" name="actions-a">'


def test_mod_menu_holds_mod_controls(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(
        client,
        auth,
        Grant.COMMENT_REMOVE,
        Grant.COMMENT_LOCK,
        Grant.USER_BAN,
        Grant.USER_MOD_NOTES,
    )
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    article = _actions(client.get(post.url_path).text, "a")

    menu = article.index(MOD_MENU)
    assert "<summary>Mod</summary>" in article[menu:]
    for marker in (
        'class="mod-control" name="mod-a"',
        'class="mod-note-control" name="mod-a"',
        'class="ban-link"',
    ):
        assert article.index(marker) > menu
    assert article.index('class="comment-reply"') < menu
    assert article.index('class="report-control"') < menu


def test_mod_menu_holds_distinguish(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment_service.thread.return_value = _thread([_own(_comment(1, "a"), holder)])

    article = _actions(client.get(post.url_path).text, "a")

    assert article.index('class="distinguish-control"') > article.index(MOD_MENU)


def test_mod_menu_holds_versions(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    edit = CommentEdit(
        comment_id=1, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    roots = build_tree([_comment(1, "a")], {1: "<p>x</p>"}, {1: [edit]})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 1)

    article = _actions(client.get(post.url_path).text, "a")

    assert article.index('<details class="edit-versions" name="mod-a">') > article.index(MOD_MENU)


def test_mod_menu_on_hidden_removed_comment(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK)
    roots = build_tree([_removed(_comment(1, "a"))], {1: None})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)

    article = _actions(client.get(post.url_path).text, "a")

    assert MOD_MENU in article
    assert "<summary>Lock</summary>" in article


def test_no_mod_menu_without_grants(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "a")])

    assert "comment-mod-menu" not in _section(client.get(post.url_path).text)


def test_comment_note_empty_slot(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])

    text = client.get(post.url_path).text

    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot"></span>' in text


def test_comment_notes_absent_for_member(
    client: TestClient,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    text = client.get(post.url_path).text

    for marker in ("mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in text


def test_comment_notes_absent_when_hidden(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    hidden = _removed(_by(_comment(1, "k3x9qa"), AUTHOR))
    roots = build_tree([hidden], {hidden.id: None})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    text = _section(client.get(post.url_path).text)

    assert '<span class="comment-author">[removed]</span>' in text
    assert "mod-note-badge" not in text
    assert "Add mod note" not in text


def test_comment_notes_absent_for_deleted_author(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    gone = User(id=8, username=None, deleted_at=DELETED_AT)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), gone)])
    mod_note_service.summaries.return_value = {8: SPAM_NOTE}

    text = _section(client.get(post.url_path).text)

    assert "mod-note-badge" not in text
    assert "Add mod note" not in text


def test_comment_note_control_admin_on_deleted_comment(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    gone = _by(_comment(1, "k3x9qa"), AUTHOR)
    gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([gone])

    section = _actions(client.get(post.url_path).text, "k3x9qa")

    assert (
        '<details id="mod-note-control-comment-k3x9qa" class="mod-note-control"'
        ' name="mod-k3x9qa">' in section
    )
    assert '<input type="hidden" name="comment" value="k3x9qa">' in section


def test_comment_htmx_created_has_badge(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    comment_service.submit.return_value = _by(_comment(2, "c1"), holder)
    mod_note_service.summaries.return_value = {holder.id: SPAM_NOTE}

    text = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {holder.id})
    assert '<span id="mod-note-badge-comment-c1" class="mod-note-badge-slot">' in text
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/Helper"' in text


def test_edit_comment_htmx_has_badge(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    comment_service.edit_comment.return_value = _by(_comment(1, "k3x9qa"), holder)
    mod_note_service.summaries.return_value = {holder.id: SPAM_NOTE}

    text = client.post(f"{COMMENTS_URL}/k3x9qa/edit", data={"text": "x"}, headers=HTMX).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {holder.id})
    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot">' in text
    assert 'class="mod-note-badge mod-note-spam_warning"' in text


def test_moderate_comment_htmx_has_badge(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_LOCK, Grant.USER_MOD_NOTES)
    moderation_service.set_comment_locked.return_value = _locked(_by(_comment(1, "k3x9qa"), AUTHOR))
    mod_note_service.summaries.return_value = {AUTHOR.id: SPAM_NOTE}

    text = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {AUTHOR.id})
    assert '<span id="mod-note-badge-comment-k3x9qa" class="mod-note-badge-slot">' in text
    assert (
        '<details id="mod-note-control-comment-k3x9qa" class="mod-note-control"'
        ' name="mod-k3x9qa">' in text
    )


# bans

BAN_LINK = '<a class="ban-link" href="/mod/bans/Commenter?post=abc123&amp;comment=k3x9qa">Ban</a>'


def test_comment_ban_link(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])

    section = _actions(client.get(post.url_path).text, "k3x9qa")

    assert BAN_LINK in section
    assert "Add mod note" not in section


@pytest.mark.parametrize("grants", [(), (Grant.USER_MOD_NOTES, Grant.COMMENT_REMOVE)])
def test_comment_ban_link_absent_without_grant(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    post: Post,
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), AUTHOR)])

    assert "/mod/bans" not in client.get(post.url_path).text


def test_comment_ban_link_absent_when_hidden(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    hidden = _removed(_by(_comment(1, "k3x9qa"), AUTHOR))
    roots = build_tree([hidden], {hidden.id: None})
    comment_service.thread.return_value = Thread(None, flatten_tree(roots), 0)

    text = _section(client.get(post.url_path).text)

    assert "/mod/bans" not in text


def test_comment_ban_link_absent_for_deleted_author(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    gone = User(id=8, username=None, deleted_at=DELETED_AT)
    comment_service.thread.return_value = _thread([_by(_comment(1, "k3x9qa"), gone)])

    text = _section(client.get(post.url_path).text)

    assert "/mod/bans" not in text


def test_moderate_comment_htmx_has_ban_link(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_LOCK, Grant.USER_BAN)
    moderation_service.set_comment_locked.return_value = _locked(_by(_comment(1, "k3x9qa"), AUTHOR))

    text = client.post(f"{COMMENTS_URL}/k3x9qa/mod/lock", headers=HTMX).text

    assert BAN_LINK in text


# distinguishing


@pytest.mark.parametrize(
    ("action", "data", "distinguished_as"),
    [
        ("distinguish", {}, DistinguishedAs.MODERATOR),
        ("distinguish", {"as": "admin", "reason": "ignored"}, DistinguishedAs.ADMIN),
        ("undistinguish", {"as": "admin"}, None),
    ],
)
def test_moderate_comment_distinguish(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    data: dict[str, str],
    distinguished_as: DistinguishedAs | None,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    moderation_service.set_comment_distinguished.return_value = _comment(1, "k3x9qa")

    response = client.post(f"/~manga/abc123/comments/K3X9QA/mod/{action}", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    post_service.post.assert_awaited_once_with("abc123")
    moderation_service.set_comment_distinguished.assert_awaited_once_with(
        actor=holder,
        post=post,
        slug="K3X9QA",
        distinguished_as=distinguished_as,
        origin=Origin("testclient", "testclient"),
    )
    moderation_service.set_comment_removed.assert_not_awaited()


def test_moderate_comment_distinguish_bad_value(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH)

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/distinguish", data={"as": "Admin"})

    assert response.status_code == 422
    moderation_service.set_comment_distinguished.assert_not_awaited()


@pytest.mark.parametrize(("error", "code"), [(NotAllowed(), 403), (CommentNotFound("k3x9qa"), 404)])
def test_moderate_comment_distinguish_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    post: Post,
    error: Exception,
    code: int,
) -> None:
    moderation_service.set_comment_distinguished.side_effect = error

    assert client.post(f"{COMMENTS_URL}/k3x9qa/mod/distinguish").status_code == code


def test_moderate_comment_distinguish_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment = _own(_comment(1, "k3x9qa", text_html="<p>words</p>"), holder)
    comment.distinguished_as = "moderator"
    moderation_service.set_comment_distinguished.return_value = comment
    mod_log_service.post_log.return_value = [
        LogEntry(
            slug="ent111",
            created_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
            action="comment_distinguished",
            actor=User(id=holder.id, username=holder.username),
            is_op=False,
            description="marked a comment as official (Moderator)",
            reason=None,
            redact_slug=None,
            post=None,
            target_user=None,
            comment=comment,
        )
    ]

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/distinguish", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    text = response.text
    assert text.lstrip().startswith(
        '<details class="comment-itself official official-moderator" open>'
    )
    assert '<span class="official-label official-moderator">Moderator</span>' in text
    assert "mod/undistinguish" in text
    log = text[text.index('<section id="post-log" class="post-log" hx-swap-oob="true">') :]
    assert '<a href="#comment-k3x9qa">a comment</a>' in log
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


@pytest.mark.parametrize(("value", "label"), [("moderator", "Moderator"), ("admin", "Admin")])
def test_comment_distinguished_mark(
    client: TestClient, comment_service: MagicMock, post: Post, value: str, label: str
) -> None:
    marked = _comment(1, "a")
    marked.distinguished_as = value
    comment_service.thread.return_value = _thread([marked, _comment(2, "b")])

    section = _section(client.get(post.url_path).text)
    first = section[: section.index('id="comment-b"')]
    second = section[section.index('id="comment-b"') :]

    assert f'<details class="comment-itself official official-{value}" open>' in first
    author = '<span class="comment-author">Commenter</span>'
    mark = f'<span class="official-label official-{value}">{label}</span>'
    assert first.index(author) < first.index(mark)
    # the author's other comment looks like anyone's
    assert '<details class="comment-itself" open>' in second
    assert "official" not in second


@pytest.mark.parametrize("state", ["removed", "deleted"])
def test_no_mark_on_placeholder_comment(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, state: str
) -> None:
    gone = _comment(1, "a")
    gone.distinguished_as = "moderator"
    if state == "removed":
        _removed(gone)
    else:
        gone.deleted_at = DELETED_AT
    comment_service.thread.return_value = _hidden_thread(gone)

    section = _section(client.get(post.url_path).text)

    assert f'<div class="comment-text">[{state}]</div>' in section
    assert "official" not in section


def test_comment_label_beside_deleted_author(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    marked = _comment(1, "a")
    marked.user = User(id=8, username="Commenter", deleted_at=DELETED_AT)
    marked.distinguished_as = "admin"
    comment_service.thread.return_value = _thread([marked])

    section = _section(client.get(post.url_path).text)

    assert re.search(
        r'<span class="comment-author">\[deleted\]</span>\s*'
        r'<span class="official-label official-admin">Admin</span>',
        section,
    )


def _comment_distinguish_form(action: str, value: str | None, word: str) -> str:
    url = f"{COMMENTS_URL}/a/mod/{action}"
    hidden = f'\n    <input type="hidden" name="as" value="{value}">' if value else ""
    return (
        f'<form class="distinguish-control" method="post" action="{url}" hx-post="{url}"'
        f' hx-target="this" hx-swap="outerHTML" hx-status:4xx="swap:none"'
        f' hx-status:5xx="swap:none" hx-status:422="swap:outerHTML"'
        f' hx-status:429="swap:outerHTML" hx-disable="find [type=submit]">'
        f'{hidden}\n    <button type="submit">{word}</button>\n  </form>'
    )


def test_comment_distinguish_control_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment_service.thread.return_value = _thread([_own(_comment(1, "a"), holder)])

    section = _section(client.get(post.url_path).text)

    assert _comment_distinguish_form("distinguish", "moderator", "Distinguish") in section
    assert "as admin" not in section
    assert "undistinguish" not in section


def test_comment_distinguish_control_admin(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    comment_service.thread.return_value = _thread([_own(_comment(1, "a"), admin)])

    section = _section(client.get(post.url_path).text)

    assert (
        _comment_distinguish_form("distinguish", "moderator", "Distinguish as moderator") in section
    )
    assert _comment_distinguish_form("distinguish", "admin", "Distinguish as admin") in section


@pytest.mark.parametrize("own", [True, False])
def test_comment_distinguish_control_absent(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post, own: bool
) -> None:
    # a holder on someone else's comment; the author without the grant
    viewer = _log_in_holder(client, auth, *(() if own else (Grant.DISTINGUISH,)))
    comment = _own(_comment(1, "a"), viewer) if own else _theirs(_comment(1, "a"))
    comment_service.thread.return_value = _thread([comment])

    assert "distinguish" not in _section(client.get(post.url_path).text)


def test_comment_undistinguish_control_author(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    marked = _own(_comment(1, "a"), holder)
    marked.distinguished_as = "moderator"
    comment_service.thread.return_value = _thread([marked])

    section = _section(client.get(post.url_path).text)

    assert _comment_distinguish_form("undistinguish", None, "Undistinguish") in section
    assert "mod/distinguish" not in section


def test_comment_undistinguish_control_admin_on_others(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    _admin(client, auth)
    marked = _theirs(_comment(1, "a"))
    marked.distinguished_as = "moderator"
    comment_service.thread.return_value = _thread([marked])

    section = _section(client.get(post.url_path).text)

    assert _comment_distinguish_form("undistinguish", None, "Undistinguish") in section
    assert "mod/distinguish" not in section


def test_comment_undistinguish_control_absent_for_former_holder(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    viewer = _log_in_holder(client, auth)
    marked = _own(_comment(1, "a"), viewer)
    marked.distinguished_as = "moderator"
    comment_service.thread.return_value = _thread([marked])

    section = _section(client.get(post.url_path).text)

    assert "distinguish-control" not in section
    assert '<span class="official-label official-moderator">Moderator</span>' in section


def test_comment_distinguish_controls_absent_on_deleted(
    client: TestClient, auth: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    admin = _admin(client, auth)
    marked = _theirs(_comment(1, "a"))
    marked.distinguished_as = "moderator"
    marked.deleted_at = DELETED_AT
    own = _own(_comment(2, "b"), admin)
    own.deleted_at = DELETED_AT
    comment_service.thread.return_value = _thread([marked, own])

    section = _section(client.get(post.url_path).text)

    assert "distinguish-control" not in section
    # the admin still sees the deleted comment, with its mark
    assert '<span class="official-label official-moderator">Moderator</span>' in section


@pytest.mark.parametrize(
    ("action", "method", "hint"),
    [
        ("remove", "set_comment_removed", False),
        ("restore", "set_comment_removed", False),
        ("lock", "set_comment_locked", True),
        ("unlock", "set_comment_locked", False),
        ("delete", "admin_delete_comment", False),
    ],
)
def test_moderate_comment_htmx_invalid_reason(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    post: Post,
    action: str,
    method: str,
    hint: bool,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=9, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    getattr(moderation_service, method).side_effect = ValueError(
        "Reasons can't contain line breaks or control characters."
    )

    response = client.post(
        f"{COMMENTS_URL}/K3X9QA/mod/{action}", data={"reason": "a\tb"}, headers=HTMX
    )

    assert response.status_code == 422
    text = response.text
    path = f"{COMMENTS_URL}/K3X9QA/mod/{action}"
    assert text.lstrip().startswith(
        f'<form id="{action}-form-k3x9qa" method="post" action="{path}" hx-post="{path}"'
    )
    described = f"{action}-reason-hint-k3x9qa " if hint else ""
    assert (
        f'id="{action}-reason-k3x9qa" name="reason" type="text" maxlength="500" value="a\tb"'
        f' aria-invalid="true" aria-describedby="{described}{action}-reason-error-k3x9qa">'
    ) in text
    assert (
        f'<p class="form-error" id="{action}-reason-error-k3x9qa">'
        "Reasons can&#39;t contain line breaks or control characters.</p>"
    ) in text
    assert "<html" not in text


def test_moderate_comment_invalid_reason_no_js(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.side_effect = ValueError("Bad reason.")

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", data={"reason": "a\tb"})

    # the error page, as before
    assert response.status_code == 422
    assert "<html" in response.text


# bookmarks

CMT_URL = f"{COMMENTS_URL}/cmt123"


@pytest.mark.parametrize(
    ("route", "method", "word", "action"),
    [
        ("bookmark", "bookmark_comment", "Unbookmark", f"{CMT_URL}/unbookmark"),
        ("unbookmark", "unbookmark_comment", "Bookmark", f"{CMT_URL}/bookmark"),
    ],
)
def test_bookmark_comment_htmx(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    route: str,
    method: str,
    word: str,
    action: str,
) -> None:
    getattr(bookmark_service, method).return_value = _comment(1, "cmt123")

    # the group in the URL is ignored: the post is found by slug
    response = client.post(f"/~manga/abc123/comments/cmt123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert f'<form class="bookmark-control" method="post" action="{action}"' in response.text
    assert f'<button type="submit">{word}</button>' in response.text
    assert "<html" not in response.text
    post_service.post.assert_awaited_once_with("abc123")
    getattr(bookmark_service, method).assert_awaited_once_with(logged_in, post, "cmt123")


def test_unbookmark_hidden_comment_htmx(
    client: TestClient, bookmark_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment = _comment(1, "cmt123")
    comment.removed_at = datetime(2026, 10, 19, tzinfo=UTC)
    bookmark_service.unbookmark_comment.return_value = comment

    response = client.post(f"{CMT_URL}/unbookmark", headers=HTMX)

    # a Bookmark button would be refused: the control goes away
    assert response.status_code == 200
    assert response.text == ""


BOOKMARK_ROUTES = pytest.mark.parametrize(
    ("route", "method"), [("bookmark", "bookmark_comment"), ("unbookmark", "unbookmark_comment")]
)


@BOOKMARK_ROUTES
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (
            {"referer": "http://testserver/~anime/abc123/ngnl_season_2_announced"},
            "/~anime/abc123#comment-cmt123",
        ),
        (
            {"referer": "http://testserver/notifications?after=abc123"},
            "/notifications?after=abc123",
        ),
        ({}, "/~anime/abc123/ngnl_season_2_announced#comment-cmt123"),
    ],
)
def test_bookmark_comment_no_js(
    client: TestClient,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    route: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    getattr(bookmark_service, method).return_value = _comment(1, "cmt123")

    response = client.post(f"{CMT_URL}/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@BOOKMARK_ROUTES
def test_bookmark_comment_logged_out(
    client: TestClient, bookmark_service: MagicMock, post: Post, route: str, method: str
) -> None:
    response = client.post(f"{CMT_URL}/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(bookmark_service, method).assert_not_awaited()


@BOOKMARK_ROUTES
def test_bookmark_comment_unknown_post(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    logged_in: Viewer,
    route: str,
    method: str,
) -> None:
    post_service.post.return_value = None

    assert client.post(f"{CMT_URL}/{route}", headers=HTMX).status_code == 404
    getattr(bookmark_service, method).assert_not_awaited()


@BOOKMARK_ROUTES
def test_bookmark_comment_not_found(
    client: TestClient,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    route: str,
    method: str,
) -> None:
    getattr(bookmark_service, method).side_effect = CommentNotFound("cmt123")

    assert client.post(f"{CMT_URL}/{route}", headers=HTMX).status_code == 404


def test_post_page_comment_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comments = [_comment(1, "c1"), _comment(2, "c2")]
    comment_service.thread.return_value = _thread(comments)
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({1}))

    text = client.get(post.url_path).text

    first = _actions(text, "c1")
    assert f'action="{COMMENTS_URL}/c1/unbookmark"' in first
    # after Link
    assert first.index('class="permalink"') < first.index('class="bookmark-control"')
    assert f'action="{COMMENTS_URL}/c2/bookmark"' in _actions(text, "c2")
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=comments)


@pytest.mark.parametrize("bookmarked", [True, False])
def test_post_page_hidden_comment_bookmark(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    bookmarked: bool,
) -> None:
    comment = _removed(_comment(1, "c1"))
    comment_service.thread.return_value = _hidden_thread(comment)
    bookmark_service.state.return_value = BookmarkState(
        comment_ids=frozenset({1}) if bookmarked else frozenset()
    )

    article = _actions(client.get(post.url_path).text, "c1")

    assert (f'action="{COMMENTS_URL}/c1/unbookmark"' in article) is bookmarked
    assert f'action="{COMMENTS_URL}/c1/bookmark"' not in article
    assert 'class="permalink"' not in article


def test_post_page_comment_bookmark_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "c1")])

    assert "bookmark-control" not in client.get(post.url_path).text


BOOKMARKED_COMMENT = BookmarkState(comment_ids=frozenset({1}))


def test_comment_created_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment = _comment(1, "c1")
    comment_service.submit.return_value = comment
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == 201
    assert f'action="{COMMENTS_URL}/c1/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(logged_in, comments=[comment])


def test_comment_edited_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment = _own(_comment(1, "k3x9qa"), logged_in)
    comment_service.edit_comment.return_value = comment
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(EDIT_URL, data={"text": "x"}, headers=HTMX)

    assert response.status_code == 200
    assert f'action="{COMMENTS_URL}/k3x9qa/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(logged_in, comments=[comment])


def test_comment_moderated_bookmark_state(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment = _removed(_comment(1, "k3x9qa"), reason=None)
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove",
        headers={**HTMX, "referer": f"http://testserver{post.url_path}"},
    )

    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert f'action="{COMMENTS_URL}/k3x9qa/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(holder, comments=[comment])


# actions on comment entries: the bookmarks page's Comments tab and the user page's

ENTRY_PAGES = [
    "/bookmarks?type=comment&after=1734567890123456",
    "/user/SomeOne?type=comment&after=1734567890123456",
]


def _from(page: str) -> dict[str, str]:
    return {"referer": f"http://testserver{page}"}


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_edit_comment_htmx_from_entry_page(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, page: str
) -> None:
    post.tags = ["spoiler.frieren"]
    post.user_id = 9
    comment = _own(_comment(1, "k3x9qa", text_html="<p>new words</p>"), logged_in)
    comment_service.edit_comment.return_value = comment

    response = client.post(EDIT_URL, data={"text": "new words"}, headers={**HTMX, **_from(page)})

    # the entry's comment is swapped in place, as on the post page
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert "<p>new words</p>" in response.text
    # the post's gate applies, but the viewer wrote the comment
    assert 'class="concealed' not in response.text


@pytest.mark.parametrize(
    ("post_user_id", "headers", "gated"),
    [
        # the post's gate, which entry pages add unless the viewer wrote the post
        *((7, _from(page), True) for page in ENTRY_PAGES),
        *((9, _from(page), False) for page in ENTRY_PAGES),
        # the post page gates the post instead
        (7, {}, False),
    ],
)
def test_moderate_comment_htmx_entry_page_gate(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    post_user_id: int,
    headers: dict[str, str],
    gated: bool,
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    post.tags = ["spoiler.frieren"]
    post.user_id = post_user_id
    moderation_service.set_comment_removed.return_value = _removed(_comment(1, "k3x9qa"))
    comment_service.comment_html.return_value = "<p>words</p>"

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers={**HTMX, **headers})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert ('<details class="concealed">' in response.text) is gated
    assert "<p>words</p>" in response.text


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_moderate_comment_distinguish_htmx_from_entry_page(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    post: Post,
    page: str,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    comment = _own(_comment(1, "k3x9qa", text_html="<p>words</p>"), holder)
    comment.distinguished_as = "moderator"
    moderation_service.set_comment_distinguished.return_value = comment

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/distinguish", headers={**HTMX, **_from(page)}
    )

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert "mod/undistinguish" in response.text
    # entry pages have no post log
    assert "post-log" not in response.text
    mod_log_service.post_log.assert_not_awaited()


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_edit_comment_from_entry_page(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, page: str
) -> None:
    comment_service.edit_comment.return_value = _own(_comment(1, "k3x9qa"), logged_in)

    response = client.post(EDIT_URL, data={"text": "words"}, headers=_from(page))

    assert response.status_code == 303
    assert response.headers["location"] == page


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_delete_comment_from_entry_page(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, page: str
) -> None:
    comment_service.delete_comment.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/k3x9qa/delete", headers=_from(page))

    assert response.status_code == 303
    assert response.headers["location"] == page


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_moderate_comment_from_entry_page(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock, post: Post, page: str
) -> None:
    _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    moderation_service.set_comment_removed.return_value = _comment(1, "k3x9qa")

    response = client.post(f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=_from(page))

    assert response.status_code == 303
    assert response.headers["location"] == page


@pytest.mark.parametrize("page", ENTRY_PAGES)
@pytest.mark.parametrize("headers", [{}, HTMX])
def test_comment_reply_from_entry_page(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    headers: dict[str, str],
    page: str,
) -> None:
    comment_service.submit.return_value = _comment(2, "m4y8rb", 1)

    response = client.post(
        COMMENTS_URL, data={"text": "Hi", "parent": "k3x9qa"}, headers={**headers, **_from(page)}
    )

    # the reply is shown on its post, which entry pages leave out
    if headers:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == f"{post.url_path}#comment-m4y8rb"
    else:
        assert response.status_code == 303
        assert response.headers["location"] == f"{post.url_path}#comment-m4y8rb"
