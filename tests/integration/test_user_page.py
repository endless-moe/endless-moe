import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member


def _new_post(client: httpx2.Client, title: str) -> str:
    """Submit a text post to ~anime and return its path without the title segment."""
    response = client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Body words", "tags": ""}
    )
    assert response.status_code == 303
    return response.headers["location"].rpartition("/")[0]


def test_user_page_comments_tab(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author, commenter, reader = register(), register(), register()
    title = f"Commented {secrets.token_hex(4)}"
    post_path = _new_post(author.client, title)
    words = f"Listed words {secrets.token_hex(4)}"
    commented = commenter.client.post(f"{post_path}/comments", data={"text": words, "tags": ""})
    assert commented.status_code == 303
    comment_slug = commented.headers["location"].rpartition("#comment-")[2]
    page_url = f"/user/{commenter.username}?type=comment"

    page = reader.client.get(page_url)

    assert page.status_code == 200
    assert f'id="comment-{comment_slug}"' in page.text
    assert f'>{title}</a> in <a href="/~anime">~anime</a>' in page.text
    assert words in page.text
    assert "No comments yet." in reader.client.get(f"/user/{author.username}?type=comment").text

    removed = admin_client.post(
        f"{post_path}/comments/{comment_slug}/mod/remove", data={"reason": ""}
    )
    assert removed.status_code == 303

    other_view = reader.client.get(page_url).text
    assert f'id="comment-{comment_slug}"' not in other_view
    assert "No comments yet." in other_view
    own_view = commenter.client.get(page_url).text
    assert f'id="comment-{comment_slug}"' in own_view
    assert '<p class="removed-label">Removed by a moderator' in own_view


def test_user_page_all_tab(register: Callable[[], Member]) -> None:
    member, reader = register(), register()
    title = f"Own post {secrets.token_hex(4)}"
    post_path = _new_post(member.client, title)
    words = f"Own words {secrets.token_hex(4)}"
    commented = member.client.post(f"{post_path}/comments", data={"text": words, "tags": ""})
    assert commented.status_code == 303
    comment_slug = commented.headers["location"].rpartition("#comment-")[2]

    page = reader.client.get(f"/user/{member.username}")

    assert page.status_code == 200
    # the newer comment is listed before the post
    comment_at = page.text.index(f'id="comment-{comment_slug}"')
    post_at = page.text.index(f'id="post-item-{post_path.rpartition("/")[2]}"')
    assert comment_at < post_at
    assert "No posts or comments yet." in reader.client.get(f"/user/{reader.username}").text
