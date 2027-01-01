"""The post page's comment tree, and the comment submit, edit, delete and source routes."""

import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.errors import Banned
from endless_moe.models import Comment, CommentEdit, Post
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import (
    CommentEditInvalid,
    CommentInvalid,
    CommentsLocked,
    NotCommentAuthor,
    Thread,
)
from endless_moe.services.mod_notes import ModNoteSummary
from tests.unit.builders import make_comment, make_post, make_thread, make_user, make_viewer
from tests.unit.routers.pages import (
    ENTRY_PAGES,
    HTMX,
    comments_section,
    page_part,
    preview_body,
    referer,
)

COMMENTS_URL = "/~anime/abc123/comments"
DELETE_URL = f"{COMMENTS_URL}/cmt123/delete"
EDIT_URL = f"{COMMENTS_URL}/cmt123/edit"
SOURCE_URL = f"{COMMENTS_URL}/CMT123/source"
EDITED_AT = datetime(2026, 10, 18, 14, 0, tzinfo=UTC)
DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
LOCKED_AT = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)


def _chain(length: int) -> list[Comment]:
    # each comment replies to the previous one. sharing the post and user keeps long chains fast
    post, user = make_post(), make_user(username="SomeOne")
    return [
        make_comment(id=n, slug=f"c{n}", parent_id=n - 1 if n else None, post=post, user=user)
        for n in range(length)
    ]


class _Page(HTMLParser):
    """Records all element ids and the attributes and ancestors of each comment."""

    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.comments: dict[str, dict[str, str | None]] = {}
        # per comment id, the ids or classes of the articles and lists around it, outermost first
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


# the tree


def test_tree_nests(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a"),
        make_comment(id=2, slug="a1", parent_id=1),
        make_comment(id=3, slug="b"),
    )

    page = _parse(client.get(post.url_path).text)

    assert page.enclosing["comment-a"][-1] == "comment-tree"
    assert page.enclosing["comment-a1"][-2:] == ["comment-a", "comment-tree-replies rail-1"]
    assert page.enclosing["comment-b"][-1] == "comment-tree"
    a, a1 = page.comments["comment-a"], page.comments["comment-a1"]
    assert (a["data-comment-depth"], a["data-comment-replies"]) == ("0", "1")
    assert (a1["data-comment-depth"], a1["data-comment-replies"]) == ("1", "0")
    assert (a["data-comment-descendants"], a1["data-comment-descendants"]) == ("1", "0")


def test_collapsed_count_copy(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a"),
        make_comment(id=2, slug="a1", parent_id=1),
        make_comment(id=3, slug="b"),
        make_comment(id=4, slug="b1", parent_id=3),
        make_comment(id=5, slug="b2", parent_id=3),
        make_comment(id=6, slug="b2x", parent_id=5),
    )

    section = comments_section(client.get(post.url_path).text)
    a = page_part(section, 'id="comment-a"', 'id="comment-a1"')
    a1 = page_part(section, 'id="comment-a1"', 'id="comment-b"')
    b = page_part(section, 'id="comment-b"', 'id="comment-b1"')

    assert '<span class="comment-collapsed-count">1 reply</span></summary>' in a
    assert "comment-collapsed-count" not in a1
    assert '<span class="comment-collapsed-count">3 replies</span></summary>' in b


def test_thread_controls_without_comments(client: TestClient, post: Post) -> None:
    # for a first comment added with htmx
    section = comments_section(client.get(post.url_path).text)

    assert '<div class="comment-tree-controls" hidden>' in section
    assert '<ol class="comment-tree">' not in section


def test_replies_rail_class(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = make_thread(*_chain(8))

    section = comments_section(client.get(post.url_path).text)

    assert re.findall(r'<ol class="(comment-tree-replies[^"]*)">', section) == [
        f"comment-tree-replies rail-{k}" for k in (1, 2, 3, 4, 5, 0, 1)
    ]


def test_reply_to_link_past_cap(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = make_thread(*_chain(102))

    text = client.get(post.url_path).text

    assert _parse(text).comments["comment-c101"]["data-comment-depth"] == "100"
    article = text[text.index('id="comment-c101"') :]
    assert article.index(
        '<a class="comment-reply-to" href="#comment-c100">Reply to SomeOne</a>'
    ) < article.index("</article>")
    assert 'class="comment-reply-to"' not in text[: text.index('id="comment-c101"')]


@pytest.mark.parametrize(
    ("field", "label"), [("deleted_at", "[deleted]"), ("removed_at", "[removed]")]
)
def test_reply_to_hidden_label(
    client: TestClient, comment_service: MagicMock, post: Post, field: str, label: str
) -> None:
    chain = _chain(102)
    setattr(chain[100], field, DELETED_AT)
    comment_service.thread.return_value = make_thread(*chain, hidden={100})

    text = client.get(post.url_path).text

    assert f'<a class="comment-reply-to" href="#comment-c100">Reply to {label}</a>' in text


def test_deep_chain_renders(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = make_thread(*_chain(2000))

    response = client.get(post.url_path)

    assert response.status_code == 200
    assert len(_parse(response.text).comments) == 2000


@pytest.mark.parametrize(
    ("count", "new_count", "heading"),
    [
        (0, 0, '<h2 data-comment-count="0">0 comments</h2>'),
        (1, 0, '<h2 data-comment-count="1">1 comment</h2>'),
        (2, 0, '<h2 data-comment-count="2">2 comments</h2>'),
        (24, 3, '<h2 data-comment-count="24" data-comment-new="3">24 comments (3 new)</h2>'),
    ],
)
def test_count_heading(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    count: int,
    new_count: int,
    heading: str,
) -> None:
    comment_service.thread.return_value = Thread(None, [], count, new_count=new_count)

    assert heading in client.get(post.url_path).text


def test_new_and_collapsed_comments(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comments = [make_comment(id=1, slug="a"), make_comment(id=2, slug="b")]
    roots = build_tree(comments, {1: "<p>x</p>", 2: "<p>x</p>"})
    tokens = flatten_tree(roots, new={2}, collapsed={1})
    comment_service.thread.return_value = Thread(None, tokens, 2, new_count=1)

    text = client.get(post.url_path).text
    a = page_part(text, '<article id="comment-a"', "</summary>")
    b = page_part(text, '<article id="comment-b"', "</summary>")

    assert a.startswith('<article id="comment-a" class="comment" ')
    assert '<details class="comment-itself">' in a
    assert b.startswith('<article id="comment-b" class="comment comment-new" ')
    assert '<details class="comment-itself" open>' in b
    assert '<span class="comment-new-label">new</span>' in b
    assert text.count('class="comment-new-label"') == 1


# one comment, by viewer


def test_comment_logged_out(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment = make_comment(
        slug="cmt123",
        user=make_user(username="SomeOne"),
        text_html="<p><strong>x</strong></p>",
        tags=["spoilers.frieren", "joke"],
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
    )
    comment_service.thread.return_value = make_thread(comment, text_html="<p>Hi</p>")

    text = client.get(post.url_path).text
    section = comments_section(text)

    heading = page_part(section, '<div class="comments-heading">', '<p class="comments-concealed"')
    controls = (
        '<div class="comment-tree-controls" hidden>'
        '<button type="button" data-tree-action="expand">Expand all</button> '
        '<button type="button" data-tree-action="collapse-replies">Collapse replies</button>'
        "</div>"
    )
    assert heading.index("</h2>") < heading.index(controls)
    assert (
        '<details class="comment-itself" open>\n'
        '  <summary class="comment-header"><span class="comment-toggle" aria-hidden="true"></span>'
    ) in section
    # not a link because user pages are a 404 when logged out
    assert '<span class="comment-author">SomeOne</span>' in section
    assert (
        f'<a class="time-link" href="{post.url_path}#comment-cmt123">'
        '<time datetime="2026-10-18T13:00:00+00:00"'
    ) in section
    assert "<li>spoilers.frieren</li><li>joke</li>" in section
    assert '<div class="post-text" hx-ignore>' in text
    assert '<div class="comment-text" hx-ignore><p><strong>x</strong></p></div>' in section
    actions = section[section.index('<div class="actions">') :]
    lines = [line.strip() for line in actions.splitlines()[1:] if line.strip()]
    assert lines[0] == (
        '<a class="permalink" href="/~anime/abc123/ngnl_season_2_announced#comment-cmt123">Link</a>'
    )
    assert (
        '<details class="source-control" name="actions-cmt123"'
        ' hx-get="/~anime/abc123/comments/cmt123/source"'
    ) in actions
    assert "<form" not in section
    assert "comment-reply" not in section
    assert "log in" not in section.lower()


def test_comment_logged_in(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", user=make_user(id=3, username="SomeOne"))
    )

    section = comments_section(client.get(post.url_path).text)

    assert '<a class="comment-author" href="/user/SomeOne">SomeOne</a>' in section
    assert 'for="text-cmt123"' in section
    assert 'for="tags-cmt123"' in section
    assert 'aria-describedby="tags-hint-cmt123"' in section
    assert 'id="tags-hint-cmt123">Only spoiler and NSFW tags. <span' in section
    assert preview_body(section, "text-post") == ""
    assert preview_body(section, "text-cmt123") == ""
    assert '<details class="comment-reply" name="actions-cmt123">' in section
    # only the author gets these
    assert "/comments/cmt123/edit" not in section
    assert "edit-control" not in section
    assert "/comments/cmt123/delete" not in section
    assert "Delete this comment" not in section
    assert "delete-control" not in section
    assert "locked-label" not in section


def test_comment_with_reply_logged_in(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a"), make_comment(id=2, slug="a1", parent_id=1)
    )

    section = comments_section(client.get(post.url_path).text)

    assert section.count('method="post" action="/~anime/abc123/comments#') == 3
    assert 'action="/~anime/abc123/comments#text-post"' in section
    assert 'action="/~anime/abc123/comments#comment-a1"' in section
    assert section.count('<details class="comment-reply" name="actions-') == 2
    assert section.count('name="parent"') == 2
    assert '<input type="hidden" name="parent" value="a">' in section
    assert '<input type="hidden" name="parent" value="a1">' in section
    # the top-level form comes after the tree
    assert section.rindex("<form") > section.rindex("</ol>")
    # one per comment and the top-level one
    assert section.count('class="comment-form"') == 3
    assert section.count(f'hx-post="{COMMENTS_URL}" hx-target="this"') == 3
    assert section.count('hx-status:201="swap:none"') == 3


def test_form_ids_unique(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a"), make_comment(id=2, slug="b")
    )

    page = _parse(client.get(post.url_path).text)

    assert [id for id, n in Counter(page.ids).items() if n > 1] == []
    assert {"text-post", "text-a", "text-b", "tags-hint-a"} <= set(page.ids)
    assert {"comment-form-post", "comment-form-a", "comment-form-b"} <= set(page.ids)


def test_own_comment(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(
            slug="cmt123",
            user=make_user(id=logged_in.id),
            text_html="<p>stored</p>",
            tags=["x", "y"],
        )
    )

    section = comments_section(client.get(post.url_path).text)

    # opening one of these closes the others because they have the same name
    assert '<details class="edit-control" name="actions-cmt123">' in section
    assert '<details class="delete-control" name="actions-cmt123">' in section
    assert '<details class="comment-reply" name="actions-cmt123">' in section
    assert 'action="/~anime/abc123/comments/cmt123/edit#edit-form-cmt123"' in section
    assert ">x\ny</textarea>" in section
    assert 'id="edit-tags-hint-cmt123">Only spoiler and NSFW tags. <span' in section
    # the stored HTML can't be used here because it would repeat the comment's element ids
    assert preview_body(section, "edit-text-cmt123") == ""
    assert "from:'closest details'" in section
    assert 'action="/~anime/abc123/comments/cmt123/delete"' in section
    assert "Delete this comment" in section
    assert "appeal-link" not in section


def test_comment_forms_offer_series_titles(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(tags=["ask", "series.frieren", "series.spice and wolf"])
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", user=make_user(id=logged_in.id), tags=["nsfw"])
    )

    section = comments_section(client.get(post.url_path).text)

    titles = 'data-titles="frieren\nspice and wolf"'
    # the reply form and the form for a top-level comment
    assert section.count(f'<tag-input data-kind="comment" {titles}>') == 2
    assert section.count(f'<tag-input data-kind="comment" data-saved="nsfw" {titles}>') == 1


def test_comment_and_reply_forms_absent_for_banned(
    client: TestClient, comment_service: MagicMock, post: Post, banned: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a"),
        make_comment(id=2, slug="own123", user=make_user(id=banned.id)),
    )

    text = client.get(post.url_path).text

    assert "comment-form" not in text
    # their own comment keeps its edit control
    assert '<details class="edit-control" name="actions-own123">' in text


def test_deleted_user_author(
    client: TestClient, log_in: Callable[[Viewer], Viewer], comment_service: MagicMock, post: Post
) -> None:
    chain = _chain(102)
    gone = make_user(username=None, deleted_at=DELETED_AT)
    for comment in chain:
        comment.user = gone
    comment_service.thread.return_value = make_thread(*chain)

    section = comments_section(client.get(post.url_path).text)

    assert '<span class="comment-author">[deleted]</span>' in section
    assert "Reply to [deleted]<" in section
    assert 'href="/user/' not in section
    log_in(make_viewer(is_admin=True))
    section = comments_section(client.get(post.url_path).text)
    assert '<span class="comment-author">[deleted user]</span>' in section
    assert "Reply to [deleted user]<" in section
    assert 'href="/user/' not in section


def test_comment_edited_marker(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", edited_at=EDITED_AT)
    )

    section = comments_section(client.get(post.url_path).text)

    assert (
        f'<span class="edited">(edited <a class="time-link" href="{post.url_path}#comment-cmt123">'
        '<time datetime="2026-10-18T14:00:00+00:00"'
    ) in section


def test_comment_versions(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    edit = CommentEdit(
        comment_id=1, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a"), make_comment(id=2, slug="b"), edits={1: [edit]}
    )

    page = client.get(post.url_path).text
    first = page_part(page, 'id="comment-a"', 'id="comment-b"')
    second = page[page.index('id="comment-b"') :]

    assert '<details class="edit-versions" name="mod-a">' in first
    assert '<pre class="markdown-source">old words</pre>' in first
    assert "edit-versions" not in second


@pytest.mark.parametrize(("value", "label"), [("moderator", "Moderator"), ("admin", "Admin")])
def test_comment_distinguished_mark(
    client: TestClient, comment_service: MagicMock, post: Post, value: str, label: str
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a", distinguished_as=value), make_comment(id=2, slug="b")
    )

    section = comments_section(client.get(post.url_path).text)
    first = section[: section.index('id="comment-b"')]
    second = section[section.index('id="comment-b"') :]

    assert f'<details class="comment-itself official official-{value}" open>' in first
    author = '<span class="comment-author">SomeOne</span>'
    mark = f'<span class="official-label official-{value}">{label}</span>'
    assert first.index(author) < first.index(mark)
    assert '<details class="comment-itself" open>' in second
    assert "official" not in second


def test_comment_label_beside_deleted_author(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(distinguished_as="admin", user=make_user(deleted_at=DELETED_AT))
    )

    section = comments_section(client.get(post.url_path).text)

    assert re.search(
        r'<span class="comment-author">\[deleted\]</span>\s*'
        r'<span class="official-label official-admin">Admin</span>',
        section,
    )


def test_post_page_summaries_one_call(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.USER_MOD_NOTES))
    post = make_post(user=make_user(id=3))
    post_service.post.return_value = post
    authors = [make_user(id=8 + n, username=f"Author{n}") for n in range(50)]
    comment_service.thread.return_value = make_thread(
        *(make_comment(id=n, slug=f"c{n}", post=post, user=authors[n % 50]) for n in range(200))
    )

    client.get(post.url_path)

    mod_note_service.summaries.assert_awaited_once_with(holder, {3} | {8 + n for n in range(50)})


# deleted and removed comments


def test_deleted_comment(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = make_comment(
        id=1,
        slug="a",
        text="secret",
        tags=["secret-tag"],
        distinguished_as="moderator",
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        edited_at=EDITED_AT,
        deleted_at=DELETED_AT,
    )
    reply = make_comment(id=2, slug="a1", parent_id=1)
    comment_service.thread.return_value = make_thread(gone, reply, hidden={1})

    section = comments_section(client.get(post.url_path).text)
    article = section[: section.index('id="comment-a1"')]

    assert '<span class="comment-author">[deleted]</span>' in article
    assert '<div class="comment-text">[deleted]</div>' in article
    assert 'datetime="2026-10-18T13:00:00+00:00"' in article
    assert "SomeOne" not in article
    assert "official" not in article
    assert "(edited" not in article
    assert '<div class="actions">' not in article
    assert "permalink" not in article
    assert "source-control" not in article
    assert "secret" not in section
    assert "deleted-visible" not in section
    # replies to a deleted comment are refused
    assert 'name="parent" value="a"' not in section
    assert 'name="parent" value="a1"' in section


def test_deleted_comment_admin(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    # the admin's own comment, so only the deletion hides its edit and delete controls
    gone = make_comment(
        id=1,
        slug="a",
        user=make_user(id=admin.id, username="MyUser"),
        text_html="<p>secret</p>",
        deleted_at=DELETED_AT,
    )
    edit = CommentEdit(
        comment_id=1, created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old words", tags=[]
    )
    comment_service.thread.return_value = make_thread(gone, edits={1: [edit]})

    section = comments_section(client.get(post.url_path).text)

    assert 'class="comment deleted-visible"' in section
    assert "Deleted · purges Nov 19" in section
    assert "<p>secret</p>" in section
    assert '<a class="comment-author" href="/user/MyUser">MyUser</a>' in section
    assert '<div class="actions">' in section
    assert '<details class="edit-versions" name="mod-a">' in section
    assert "edit-control" not in section
    assert "delete-control" not in section
    assert 'class="comment-reply"' not in section
    assert 'name="parent" value="a"' not in section


def test_own_deleted_comment(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = make_comment(
        id=1, user=make_user(id=logged_in.id), deleted_at=DELETED_AT, admin_deleted=False
    )
    comment_service.thread.return_value = make_thread(gone, hidden={1})

    section = comments_section(client.get(post.url_path).text)

    assert '<div class="comment-text">[deleted]</div>' in section
    assert "edit-control" not in section
    assert "deleted-label" not in section
    assert "appeal-link" not in section


def test_admin_deleted_comment_notice_author(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = make_comment(
        id=1,
        slug="cmt123",
        user=make_user(id=logged_in.id),
        text="secret",
        tags=["secret-tag"],
        deleted_at=DELETED_AT,
        admin_deleted=True,
    )
    comment_service.thread.return_value = make_thread(gone, hidden={1})

    section = comments_section(client.get(post.url_path).text)

    assert (
        '<p class="deleted-label">Deleted by an admin '
        '<a class="appeal-link" href="/messages/appeal/abc123/cmt123">Appeal</a></p>'
    ) in section
    assert '<div class="comment-text">[deleted]</div>' in section
    assert "secret" not in section


def test_admin_deleted_comment_notice_admin(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(text_html="<p>secret</p>", deleted_at=DELETED_AT, admin_deleted=True)
    )

    section = comments_section(client.get(post.url_path).text)

    assert '<p class="deleted-label">Deleted by an admin · purges Nov 19</p>' in section
    assert "<p>secret</p>" in section
    assert "appeal-link" not in section


def test_admin_deleted_comment_notice_remove_holder(
    client: TestClient, log_in: Callable[[Viewer], Viewer], comment_service: MagicMock, post: Post
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    gone = make_comment(
        id=1, text="secret", tags=["secret-tag"], deleted_at=DELETED_AT, admin_deleted=True
    )
    comment_service.thread.return_value = make_thread(gone, hidden={1})

    section = comments_section(client.get(post.url_path).text)

    assert '<p class="deleted-label">Deleted by an admin</p>' in section
    assert "appeal-link" not in section
    assert "secret" not in section


@pytest.mark.parametrize(
    "viewer",
    [make_viewer(), make_viewer(Grant.COMMENT_LOCK), make_viewer(Grant.POST_REMOVE)],
    ids=["member", "lock", "other_remove"],
)
def test_admin_deleted_comment_notice_other_viewer(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
    viewer: Viewer,
) -> None:
    log_in(viewer)
    # a reply keeps the placeholder in the tree for this viewer
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a", deleted_at=DELETED_AT, admin_deleted=True),
        make_comment(id=2, slug="a1", parent_id=1),
        hidden={1},
    )

    section = comments_section(client.get(post.url_path).text)

    assert '<div class="comment-text">[deleted]</div>' in section
    assert "deleted-label" not in section
    assert "appeal-link" not in section


def test_removed_comment(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = make_comment(
        id=1,
        slug="a",
        text="secret",
        tags=["secret-tag"],
        distinguished_as="moderator",
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        removal_reason="off topic",
    )
    reply = make_comment(id=2, slug="a1", parent_id=1)
    comment_service.thread.return_value = make_thread(gone, reply, hidden={1})

    section = comments_section(client.get(post.url_path).text)
    article = section[: section.index('id="comment-a1"')]
    summary = page_part(article, "<summary", "</summary>")

    assert '<details class="comment-itself" open>' in article
    assert '<span class="comment-author">[removed]</span>' in summary
    assert '<span class="comment-collapsed-count">1 reply</span>' in summary
    assert '<div class="comment-text">[removed]</div>' in article
    assert "SomeOne" not in article
    assert "official" not in article
    assert "secret" not in section
    assert "off topic" not in section
    assert "ModName" not in section
    # only the removed comment can't be replied to
    assert 'name="parent" value="a"' not in section
    assert 'name="parent" value="a1"' in section


def test_removed_comment_holder(
    client: TestClient, log_in: Callable[[Viewer], Viewer], comment_service: MagicMock, post: Post
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    comment_service.thread.return_value = make_thread(
        make_comment(
            removed_at=DELETED_AT,
            removed_by=make_user(id=5, username="ModName"),
            removal_reason="off topic",
        )
    )

    section = comments_section(client.get(post.url_path).text)

    assert section.index("</summary>") < section.index(
        '<p class="removed-label">Removed by ModName: off topic</p>'
    )
    assert "appeal-link" not in section


def test_removed_comment_author_sees_notice(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(
            slug="cmt123",
            user=make_user(id=logged_in.id),
            removed_at=DELETED_AT,
            removed_by=make_user(id=5, username="ModName"),
            removal_reason="off topic",
        )
    )

    section = comments_section(client.get(post.url_path).text)

    assert (
        '<p class="removed-label">Removed by a moderator '
        '<a class="appeal-link" href="/messages/appeal/abc123/cmt123">Appeal</a></p>'
    ) in section
    assert "ModName" not in section
    assert "off topic" not in section
    # the author can still reply to their removed comment
    assert 'name="parent" value="cmt123"' in section


def test_removed_deleted_comment_admin_author_no_appeal_link(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(
            user=make_user(id=admin.id),
            removed_at=DELETED_AT,
            removed_by=make_user(id=5, username="ModName"),
            deleted_at=DELETED_AT,
        )
    )

    section = comments_section(client.get(post.url_path).text)

    assert "removed-label" in section
    assert "appeal-link" not in section


# deleted and locked posts, and locked comments


def test_deleted_post_has_no_reply_forms(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(deleted_at=DELETED_AT)
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(make_comment())

    section = comments_section(client.get(post.url_path).text)

    # the comment's own Report form stays
    assert "comment-form" not in section
    assert "comment-reply" not in section


def test_deleted_post_comment_delete_control(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(deleted_at=DELETED_AT)
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", user=make_user(id=logged_in.id))
    )

    section = comments_section(client.get(post.url_path).text)

    # a deleted post only refuses new comments
    assert 'action="/~anime/abc123/comments/cmt123/delete"' in section
    assert "Delete this comment" in section
    assert "comment-reply" not in section


def test_locked_post_member(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(locked_at=LOCKED_AT)
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(make_comment())

    section = comments_section(client.get(post.url_path).text)

    assert '<p class="locked-label">Comments are locked.</p>' in section
    # the comment's own Report form stays
    assert "comment-form" not in section
    assert "comment-reply" not in section


def test_locked_post_logged_out(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(locked_at=LOCKED_AT)
    post_service.post.return_value = post

    assert "Comments are locked." in comments_section(client.get(post.url_path).text)


@pytest.mark.parametrize("grant", [Grant.POST_LOCK, Grant.ALL])
def test_locked_post_holder(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    grant: Grant,
) -> None:
    log_in(make_viewer(grant))
    post = make_post(locked_at=LOCKED_AT)
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(make_comment(slug="cmt123"))

    section = comments_section(client.get(post.url_path).text)

    assert "Comments are locked." in section
    assert 'id="comment-form-post"' in section
    assert 'name="parent" value="cmt123"' in section


@pytest.mark.parametrize(("reason", "label"), [("heated", "Locked: heated"), (None, "Locked")])
def test_locked_comment_marker_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post, reason: str | None, label: str
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(locked_at=LOCKED_AT, lock_reason=reason)
    )

    section = comments_section(client.get(post.url_path).text)

    assert f'<span class="locked-label">{label}</span>' in section


def test_locked_comment_marker_on_hidden(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    gone = make_comment(
        id=1,
        slug="a",
        text="secret",
        removed_at=DELETED_AT,
        locked_at=LOCKED_AT,
        lock_reason="heated",
    )
    reply = make_comment(id=2, slug="a1", parent_id=1)
    comment_service.thread.return_value = make_thread(gone, reply, hidden={1})

    section = comments_section(client.get(post.url_path).text)

    assert '<span class="locked-label">Locked: heated</span>' in section
    assert "secret" not in section


def test_locked_comment_no_reply_for_member(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="a", locked_at=LOCKED_AT),
        make_comment(id=2, slug="a1", parent_id=1),
    )

    section = comments_section(client.get(post.url_path).text)

    assert 'name="parent" value="a"' not in section
    # its existing replies can still be replied to
    assert 'name="parent" value="a1"' in section
    assert 'id="comment-form-post"' in section


@pytest.mark.parametrize("grant", [Grant.COMMENT_LOCK, Grant.ALL])
def test_locked_comment_reply_for_holder(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    post: Post,
    grant: Grant,
) -> None:
    log_in(make_viewer(grant))
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", locked_at=LOCKED_AT)
    )

    section = comments_section(client.get(post.url_path).text)

    assert 'name="parent" value="cmt123"' in section


# spoiler and nsfw gates


def _gated_part(html: str) -> str:
    return page_part(html, '<article id="comment-cmt123"', '<div class="actions">')


def test_comment_uncovered_gated(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", text_html="<p>a comment</p>", tags=["spoiler.frieren"]),
        text_html="<p>post text</p>",
    )

    comment = _gated_part(client.get(post.url_path).text)

    gate_at = comment.index('<details class="concealed">')
    label_at = comment.index('<span class="concealed-label">Spoiler: frieren</span>')
    text_at = comment.index('<div class="comment-text" hx-ignore><p>a comment</p></div>')
    assert gate_at < label_at < text_at < comment.index("</details>", text_at)
    assert comment.index('<li class="tag-spoiler">spoiler.frieren</li>') < gate_at


def test_comment_covered_not_gated(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"])
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", tags=["spoiler.frieren"]), text_html="<p>post text</p>"
    )

    text = client.get(post.url_path).text

    assert text.count('<details class="concealed') == 1
    assert '<details class="concealed' not in _gated_part(text)


def test_comment_bare_spoiler_gated_in_bare_post(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=["spoiler"])
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", tags=["spoiler"]), text_html="<p>post text</p>"
    )

    text = client.get(post.url_path).text

    assert text.count('<details class="concealed">') == 2
    assert '<details class="concealed">' in _gated_part(text)


def test_comment_author_not_gated(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", user=make_user(id=logged_in.id), tags=["nsfw"])
    )

    comment = _gated_part(client.get(post.url_path).text)

    assert '<li class="tag-nsfw">nsfw</li>' in comment
    assert 'class="concealed' not in comment


# every route


@pytest.mark.parametrize(
    ("url", "method"),
    [(COMMENTS_URL, "submit"), (DELETE_URL, "delete_comment"), (EDIT_URL, "edit_comment")],
)
def test_comment_routes_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post, url: str, method: str
) -> None:
    response = client.post(url, data={"text": "Hi"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(comment_service, method).assert_not_awaited()


@pytest.mark.parametrize(
    ("url", "method", "headers"),
    [
        (COMMENTS_URL, "submit", {}),
        (COMMENTS_URL, "submit", HTMX),
        (DELETE_URL, "delete_comment", {}),
        (EDIT_URL, "edit_comment", {}),
    ],
)
def test_comment_routes_unknown_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    logged_in: Viewer,
    url: str,
    method: str,
    headers: dict[str, str],
) -> None:
    response = client.post(url, data={"text": "Hi"}, headers=headers)

    assert response.status_code == 404
    post_service.post.assert_awaited_once_with("abc123")
    getattr(comment_service, method).assert_not_awaited()


@pytest.mark.parametrize(
    ("url", "method", "headers", "error", "status_code"),
    [
        (COMMENTS_URL, "submit", {}, CommentNotFound("gone12"), 404),
        (COMMENTS_URL, "submit", {}, CommentsLocked("abc123"), 403),
        (COMMENTS_URL, "submit", HTMX, CommentsLocked("cmt123"), 403),
        (DELETE_URL, "delete_comment", {}, NotCommentAuthor("cmt123"), 403),
        (DELETE_URL, "delete_comment", {}, CommentNotFound("cmt123"), 404),
        (EDIT_URL, "edit_comment", {}, NotCommentAuthor("cmt123"), 403),
        (EDIT_URL, "edit_comment", {}, CommentNotFound("cmt123"), 404),
    ],
)
def test_comment_routes_refused(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    url: str,
    method: str,
    headers: dict[str, str],
    error: Exception,
    status_code: int,
) -> None:
    getattr(comment_service, method).side_effect = error

    response = client.post(url, data={"text": "Hi", "parent": "cmt123"}, headers=headers)

    assert response.status_code == status_code


@pytest.mark.parametrize("page", ENTRY_PAGES)
@pytest.mark.parametrize(
    ("url", "method"), [(DELETE_URL, "delete_comment"), (EDIT_URL, "edit_comment")]
)
def test_comment_routes_from_entry_page(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    url: str,
    method: str,
    page: str,
) -> None:
    getattr(comment_service, method).return_value = make_comment(user=make_user(id=logged_in.id))

    response = client.post(url, data={"text": "words"}, headers=referer(page))

    assert response.status_code == 303
    assert response.headers["location"] == page


@pytest.mark.parametrize("headers", [HTMX, {}])
@pytest.mark.parametrize(
    ("url", "method", "error", "field_id"),
    [
        (
            COMMENTS_URL,
            "submit",
            CommentInvalid("cmt123", {"text": "typed", "tags": ""}, {"tags": "Bad."}),
            "text-cmt123",
        ),
        (
            EDIT_URL,
            "edit_comment",
            CommentEditInvalid("cmt123", [], {"text": "typed", "tags": ""}, {"tags": "Bad."}),
            "edit-text-cmt123",
        ),
    ],
)
def test_comment_routes_invalid_preview(
    client: TestClient,
    comment_service: MagicMock,
    preview_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    url: str,
    method: str,
    error: Exception,
    field_id: str,
    headers: dict[str, str],
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(slug="cmt123", user=make_user(id=logged_in.id))
    )
    getattr(comment_service, method).side_effect = error
    preview_service.form_preview.return_value = "<p>typed</p>"

    response = client.post(url, data={"text": "typed", "parent": "cmt123"}, headers=headers)

    assert response.status_code == 422
    assert preview_body(response.text, field_id) == "<p>typed</p>"
    preview_service.form_preview.assert_awaited_once_with("typed")


@pytest.mark.parametrize(("url", "method"), [(COMMENTS_URL, "submit"), (EDIT_URL, "edit_comment")])
def test_comment_routes_htmx_mod_note_badge(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    post: Post,
    url: str,
    method: str,
) -> None:
    holder = log_in(make_viewer(Grant.USER_MOD_NOTES))
    getattr(comment_service, method).return_value = make_comment(
        slug="cmt123", user=make_user(id=holder.id, username="MyUser")
    )
    noted_at = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    mod_note_service.summaries.return_value = {
        holder.id: ModNoteSummary(2, "spam_warning", "Spam warning", "links to spam", noted_at)
    }

    text = client.post(url, data={"text": "Hi"}, headers=HTMX).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {holder.id})
    assert '<span id="mod-note-badge-comment-cmt123" class="mod-note-badge-slot">' in text
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/MyUser"' in text


# submitting


@pytest.mark.parametrize(
    ("data", "parent_slug", "text", "tags"),
    [
        ({"text": "Hi", "tags": "a", "parent": ""}, None, "Hi", "a"),
        ({"text": "Hi", "parent": "cmt123"}, "cmt123", "Hi", ""),
        ({}, None, "", ""),
    ],
    ids=["top_level", "reply", "missing_fields"],
)
def test_comment(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    data: dict[str, str],
    parent_slug: str | None,
    text: str,
    tags: str,
) -> None:
    comment_service.submit.return_value = make_comment(slug="new123")

    # the group in the URL isn't checked
    response = client.post("/~manga/abc123/comments", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-new123"
    comment_service.submit.assert_awaited_once_with(
        actor=logged_in, post=post, parent_slug=parent_slug, text=text, tags=tags
    )


@pytest.mark.parametrize("headers", [{}, HTMX])
def test_comment_banned(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    banned: Viewer,
    headers: dict[str, str],
) -> None:
    comment_service.submit.side_effect = Banned

    response = client.post(COMMENTS_URL, data={"text": "Hi", "parent": "cmt123"}, headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_comment_invalid_top_level(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.thread.return_value = make_thread(make_comment(slug="cmt123"))
    comment_service.submit.side_effect = CommentInvalid(
        None, {"text": "x <b>", "tags": "a\nb"}, {"tags": "Tag error."}
    )

    response = client.post(COMMENTS_URL, data={"text": "x <b>", "tags": "A\nB"})

    assert response.status_code == 422
    post_service.record_visit.assert_not_awaited()
    comment_service.thread.assert_awaited_once_with(post, logged_in, None)
    section = comments_section(response.text)
    assert ">x &lt;b&gt;</textarea>" in section
    assert ">a\nb</textarea>" in section
    assert '<p class="form-error" id="tags-error-post">Tag error.</p>' in section
    assert 'aria-describedby="tags-hint-post tags-error-post"' in section
    # only the comments' .comment-itself details are open
    assert section.count('" open>') == section.count('<details class="comment-itself" open>')
    assert 'role="alert"' not in section
    # the reply form stays empty
    assert "tags-error-cmt123" not in section


def test_comment_invalid_reply(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="cmt123"), make_comment(id=2, slug="other1")
    )
    comment_service.submit.side_effect = CommentInvalid(
        "cmt123", {"text": "", "tags": ""}, {"text": "Comments can't be blank."}
    )

    response = client.post(COMMENTS_URL, data={"text": "", "parent": "CMT123"})

    assert response.status_code == 422
    section = comments_section(response.text)
    # every comment's .comment-itself is open, plus the reply control
    assert section.count('" open>') == section.count('<details class="comment-itself" open>') + 1
    reply = page_part(section, 'id="comment-cmt123"', 'id="comment-other1"')
    assert '<details class="comment-reply" name="actions-cmt123" open>' in reply
    assert '<p class="form-error" id="text-error-cmt123">' in reply
    assert 'role="alert"' not in section
    # the top-level form stays empty
    assert "text-error-post" not in section


def test_comment_htmx_top_level(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = make_comment(slug="new123")

    response = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == 201
    text = response.text
    page = _parse(text)
    assert list(page.comments) == ["comment-new123"]
    assert page.comments["comment-new123"]["data-comment-depth"] == "0"
    item = page_part(text, '<li class="comment-tree-item">', "</li>")
    assert '<details class="comment-reply" name="actions-new123">' in item
    assert '<form id="comment-form-new123"' in item
    form = text[text.index('<form id="comment-form-post"') :]
    assert text.index('<article id="comment-new123"') < text.index('<form id="comment-form-post"')
    assert "></textarea>" in form[: form.index("</textarea>") + len("</textarea>")]
    assert 'name="parent"' not in form
    assert "<html" not in text
    assert "<section" not in text
    comment_service.thread.assert_not_awaited()


def test_comment_htmx_reply_created(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.return_value = make_comment(id=2, slug="new123", parent_id=1)

    response = client.post(COMMENTS_URL, data={"text": "Hi", "parent": "CMT123"}, headers=HTMX)

    assert response.status_code == 201
    page = _parse(response.text)
    assert list(page.comments) == ["comment-new123"]
    # always 0 here. the next page load renders it at its real depth
    assert page.comments["comment-new123"]["data-comment-depth"] == "0"
    assert "comment-reply-to" not in response.text
    form = response.text[response.text.rindex("<form") :]
    assert form.startswith('<form id="comment-form-cmt123"')
    assert '<input type="hidden" name="parent" value="cmt123">' in form
    comment_service.thread.assert_not_awaited()


def test_comment_htmx_invalid_returns_form(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.submit.side_effect = CommentInvalid(
        "cmt123", {"text": "x <b>", "tags": ""}, {"text": "Too long."}
    )

    response = client.post(COMMENTS_URL, data={"text": "x <b>", "parent": "cmt123"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="comment-form-cmt123"')
    assert ">x &lt;b&gt;</textarea>" in response.text
    assert '<p class="form-error" id="text-error-cmt123">Too long.</p>' in response.text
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


# entry pages leave replies out, so a reply made on one is shown on its post
@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_comment_reply_from_entry_page(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, page: str
) -> None:
    comment_service.submit.return_value = make_comment(slug="new123", parent_id=1)

    response = client.post(
        COMMENTS_URL, data={"text": "Hi", "parent": "cmt123"}, headers=referer(page)
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-new123"


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_comment_reply_from_entry_page_htmx(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, page: str
) -> None:
    comment_service.submit.return_value = make_comment(slug="new123", parent_id=1)

    response = client.post(
        COMMENTS_URL, data={"text": "Hi", "parent": "cmt123"}, headers={**HTMX, **referer(page)}
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == f"{post.url_path}#comment-new123"


# deleting


def test_delete_comment(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.delete_comment.return_value = make_comment(slug="cmt123")

    # the group in the URL isn't checked
    response = client.post("/~manga/abc123/comments/CMT123/delete")

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.delete_comment.assert_awaited_once_with(
        actor=logged_in, post=post, slug="CMT123"
    )


def test_delete_comment_on_deleted_post(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(deleted_at=DELETED_AT)
    post_service.post.return_value = post
    comment_service.delete_comment.return_value = make_comment(slug="cmt123")

    response = client.post(DELETE_URL)

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123#comment-cmt123"
    comment_service.delete_comment.assert_awaited_once_with(
        actor=logged_in, post=post, slug="cmt123"
    )


# editing


def test_edit_comment(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment_service.edit_comment.return_value = make_comment(
        slug="cmt123", user=make_user(id=logged_in.id)
    )

    # the group in the URL isn't checked
    response = client.post(
        "/~manga/abc123/comments/CMT123/edit", data={"text": "words", "tags": "a"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-cmt123"
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.edit_comment.assert_awaited_once_with(
        actor=logged_in, post=post, slug="CMT123", text="words", tags="a"
    )


def test_edit_comment_htmx(
    client: TestClient,
    comment_service: MagicMock,
    vote_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment = make_comment(
        slug="cmt123",
        user=make_user(id=logged_in.id),
        text_html="<p>new words</p>",
        edited_at=EDITED_AT,
        vote_count=3,
    )
    comment_service.edit_comment.return_value = comment

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<details class="comment-itself" open>')
    assert "<p>new words</p>" in response.text
    assert '(edited <a class="time-link" href="' in response.text
    # the comment's own controls come back with it, filled with the saved values
    assert (
        'class="permalink" href="/~anime/abc123/ngnl_season_2_announced#comment-cmt123"'
        in response.text
    )
    assert 'hx-get="/~anime/abc123/comments/cmt123/source"' in response.text
    assert 'id="edit-form-cmt123"' in response.text
    assert 'id="comment-form-cmt123"' in response.text
    assert '<span class="vote-count">3 votes</span>' in response.text
    vote_service.state.assert_awaited_once_with(logged_in, comments=[comment])
    # only admins see earlier versions and only after a page load
    assert "edit-versions" not in response.text
    assert "<article" not in response.text
    assert "comment-tree-item" not in response.text
    comment_service.thread.assert_not_awaited()


def test_edit_comment_htmx_reads_post_tags(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.post.return_value = make_post(tags=["spoiler.frieren"])
    comment_service.edit_comment.return_value = make_comment(
        user=make_user(id=logged_in.id), tags=["spoiler.oshi no ko"]
    )

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert '<li class="tag-spoiler">spoiler.oshi no ko</li>' in response.text
    # comments aren't gated for their author
    assert 'class="concealed' not in response.text


@pytest.mark.parametrize("page", ENTRY_PAGES)
def test_edit_comment_htmx_from_entry_page(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    logged_in: Viewer,
    page: str,
) -> None:
    post_service.post.return_value = make_post(tags=["spoiler.frieren"], user=make_user(id=3))
    comment_service.edit_comment.return_value = make_comment(
        slug="cmt123", user=make_user(id=logged_in.id), text_html="<p>new words</p>"
    )

    response = client.post(EDIT_URL, data={"text": "new words"}, headers={**HTMX, **referer(page)})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#comment-cmt123 > .comment-itself"
    assert "<p>new words</p>" in response.text
    # the post's gate applies, but the viewer wrote the comment
    assert 'class="concealed' not in response.text


def test_edit_removed_comment_htmx_has_appeal_link(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.edit_comment.return_value = make_comment(
        slug="cmt123",
        user=make_user(id=logged_in.id),
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        removal_reason="off topic",
    )

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert (
        '<p class="removed-label">Removed by a moderator '
        '<a class="appeal-link" href="/messages/appeal/abc123/cmt123">Appeal</a></p>'
    ) in response.text


def test_edit_comment_invalid_htmx(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment_service.edit_comment.side_effect = CommentEditInvalid(
        "cmt123", ["old", "nsfw"], {"text": "", "tags": "a"}, {"text": "Comments can't be blank."}
    )

    response = client.post(EDIT_URL, data={"text": " ", "tags": "a"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="edit-form-cmt123"')
    assert 'action="/~anime/abc123/comments/cmt123/edit#edit-form-cmt123"' in response.text
    assert '<p class="form-error" id="edit-text-error-cmt123">' in response.text
    assert ">a</textarea>" in response.text
    assert '<tag-input data-kind="comment" data-saved="old\nnsfw">' in response.text
    comment_service.thread.assert_not_awaited()


def test_edit_comment_invalid_no_js(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    author = make_user(id=logged_in.id)
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="cmt123", user=author),
        make_comment(id=2, slug="other1", user=author),
    )
    comment_service.edit_comment.side_effect = CommentEditInvalid(
        "cmt123", [], {"text": "typed", "tags": ""}, {"text": "Too long."}
    )

    response = client.post(EDIT_URL, data={"text": "typed"})

    assert response.status_code == 422
    section = comments_section(response.text)
    assert '<details class="edit-control" name="actions-cmt123" open>' in section
    assert '<details class="edit-control" name="actions-other1">' in section
    assert ">typed</textarea>" in section
    assert "Too long." in section


# the source


def test_comment_source_htmx(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, post: Post
) -> None:
    comment_service.comment_source.return_value = "**hi** <script>x</script>"

    # the group in the URL isn't checked
    response = client.get("/~manga/abc123/comments/CMT123/source", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        '<pre class="markdown-source">**hi** &lt;script&gt;x&lt;/script&gt;</pre>'
    )
    assert response.headers["vary"] == "HX-Request"
    post_service.post.assert_awaited_once_with("abc123")
    comment_service.comment_source.assert_awaited_once_with(post, "CMT123", None)


def test_comment_source_page(client: TestClient, comment_service: MagicMock, post: Post) -> None:
    comment_service.comment_source.return_value = "**hi**"

    response = client.get(SOURCE_URL)

    assert "<title>Source - endless.moe</title>" in response.text
    assert f'<a href="{post.url_path}#comment-cmt123">Back</a>' in response.text


def test_comment_source_admin(
    client: TestClient, admin: Viewer, comment_service: MagicMock, post: Post
) -> None:
    comment_service.comment_source.return_value = "x"

    client.get(SOURCE_URL, headers=HTMX)

    comment_service.comment_source.assert_awaited_once_with(post, "CMT123", admin)


def test_comment_source_unknown_post(client: TestClient, comment_service: MagicMock) -> None:
    assert client.get(SOURCE_URL).status_code == 404
    comment_service.comment_source.assert_not_awaited()


def test_comment_source_not_found(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.comment_source.side_effect = CommentNotFound("CMT123")

    assert client.get(SOURCE_URL).status_code == 404
