import html
import re
import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import BASE_URL, Member


def _new_post(client: httpx2.Client, title: str) -> str:
    """Submit a text post to ~anime and return its path without the title segment."""
    response = client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Body words", "tags": ""}
    )
    assert response.status_code == 303
    return response.headers["location"].rpartition("/")[0]


def _item(html: str, post_path: str) -> str:
    """Return the post's listing item on `html`."""
    slug = post_path.rpartition("/")[2]
    start = html.index(f'<article id="post-item-{slug}"')
    return html[start : html.index("</article>", start)]


def test_bookmarks_page(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, reader, holder = register(), register(), register()
    granted = admin_client.post(f"/user/{holder.username}/grants", data={"grants": ["post.remove"]})
    assert granted.status_code == 303
    title = f"Bookmarked {secrets.token_hex(4)}"
    post_path = _new_post(author.client, title)

    bookmarked = reader.client.post(
        f"{post_path}/bookmark", headers={"Referer": f"{BASE_URL}{post_path}"}
    )

    assert bookmarked.status_code == 303
    page = reader.client.get("/bookmarks?type=post")
    assert page.status_code == 200
    item = _item(page.text, post_path)
    assert f">{title}</a>" in item
    assert f'action="{post_path}/unbookmark"' in item
    assert "No bookmarked posts" in author.client.get("/bookmarks?type=post").text

    assert holder.client.post(f"{post_path}/mod/remove", data={"reason": ""}).status_code == 303

    item = _item(reader.client.get("/bookmarks?type=post").text, post_path)
    assert f'<a href="{post_path}">[removed]</a>' in item
    assert title not in item
    assert f'action="{post_path}/unbookmark"' in item

    unbookmarked = reader.client.post(
        f"{post_path}/unbookmark", headers={"Referer": f"{BASE_URL}/bookmarks"}
    )

    assert unbookmarked.status_code == 303
    assert unbookmarked.headers["location"] == "/bookmarks"
    assert "No bookmarks" in reader.client.get("/bookmarks").text


def test_bookmarks_comments_tab(register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    title = f"Commented {secrets.token_hex(4)}"
    post_path = _new_post(author.client, title)
    commented = reader.client.post(
        f"{post_path}/comments", data={"text": "First words", "tags": ""}
    )
    assert commented.status_code == 303
    comment_slug = commented.headers["location"].rpartition("#comment-")[2]
    comment_url = f"{post_path}/comments/{comment_slug}"

    bookmarked = reader.client.post(f"{comment_url}/bookmark")

    assert bookmarked.status_code == 303
    page = reader.client.get("/bookmarks?type=comment").text
    assert f'Comment on <a href="{post_path}/' in page
    assert f'>{title}</a> in <a href="/~anime">~anime</a>' in page
    assert "First words" in page
    assert f'action="{comment_url}/unbookmark"' in page
    assert "No bookmarked comments" in author.client.get("/bookmarks?type=comment").text

    tab = f"{BASE_URL}/bookmarks?type=comment"
    edited = reader.client.post(
        f"{comment_url}/edit",
        data={"text": "Second words", "tags": ""},
        headers={"Referer": tab},
    )

    assert edited.status_code == 303
    assert edited.headers["location"] == "/bookmarks?type=comment"
    page = reader.client.get("/bookmarks?type=comment").text
    assert "Second words" in page
    assert "First words" not in page


def test_bookmarks_all_tab(register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    assert "No bookmarks" in reader.client.get("/bookmarks").text
    title = f"Both kinds {secrets.token_hex(4)}"
    post_path = _new_post(author.client, title)
    commented = author.client.post(f"{post_path}/comments", data={"text": "Words", "tags": ""})
    assert commented.status_code == 303
    comment_slug = commented.headers["location"].rpartition("#comment-")[2]

    assert reader.client.post(f"{post_path}/bookmark").status_code == 303
    assert reader.client.post(f"{post_path}/comments/{comment_slug}/bookmark").status_code == 303

    page = reader.client.get("/bookmarks").text
    assert '<a href="/bookmarks" aria-current="page">All</a>' in page
    post_slug = post_path.rpartition("/")[2]
    # newest bookmark first
    assert page.index(f'<article id="comment-{comment_slug}"') < page.index(
        f'<article id="post-item-{post_slug}"'
    )


def _page_link(page: str, rel: str) -> str:
    match = re.search(rf'<a href="([^"]*)" rel="{rel}">', page)
    assert match is not None
    return html.unescape(match.group(1))


def test_bookmarks_next_then_prev(register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    # more than one page of bookmarks
    for n in range(26):
        post_path = _new_post(author.client, f"Paged {n} {secrets.token_hex(4)}")
        assert reader.client.post(f"{post_path}/bookmark").status_code == 303
    item_id = re.compile(r'<article id="(post-item-[^"]+)"')
    first = reader.client.get("/bookmarks?type=post").text
    first_ids = item_id.findall(first)
    assert len(first_ids) == 25
    assert 'rel="prev"' not in first

    next_link = _page_link(first, "next")
    assert next_link.startswith("/bookmarks?type=post&after=")
    second = reader.client.get(next_link).text
    assert len(item_id.findall(second)) == 1
    prev_link = _page_link(second, "prev")
    assert prev_link.startswith("/bookmarks?type=post&before=")
    back = reader.client.get(prev_link).text

    assert item_id.findall(back) == first_ids
    assert 'rel="prev"' not in back
