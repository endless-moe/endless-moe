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


def test_ignore_post(client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    title = f"Ignored {secrets.token_hex(4)}"
    post_path = _new_post(author.client, title)
    assert title in reader.client.get("/").text

    ignored = reader.client.post(f"{post_path}/ignore", headers={"Referer": f"{BASE_URL}/"})

    assert ignored.status_code == 303
    assert ignored.headers["location"] == "/"
    assert title not in reader.client.get("/").text
    assert title not in reader.client.get("/~anime").text
    for viewer in (author.client, client):
        assert title in viewer.get("/").text
        assert title in viewer.get("/~anime").text
    user_page = reader.client.get(f"/user/{author.username}").text
    assert title in user_page
    assert f'action="{post_path}/unignore"' in user_page
    post_page = reader.client.get(post_path, follow_redirects=True).text
    assert title in post_page
    assert f'action="{post_path}/unignore"' in post_page

    unignored = reader.client.post(f"{post_path}/unignore", headers={"Referer": f"{BASE_URL}/"})

    assert unignored.status_code == 303
    assert unignored.headers["location"] == "/"
    front_page = reader.client.get("/").text
    assert title in front_page
    assert f'action="{post_path}/ignore"' in front_page


def test_ignored_page(client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    older_title = f"Ignored first {secrets.token_hex(4)}"
    newer_title = f"Ignored second {secrets.token_hex(4)}"
    older_path = _new_post(author.client, older_title)
    newer_path = _new_post(author.client, newer_title)
    # ignored in this order, so the older post has the newer ignore
    assert reader.client.post(f"{newer_path}/ignore").status_code == 303
    assert reader.client.post(f"{older_path}/ignore").status_code == 303

    page = reader.client.get("/ignored")

    assert page.status_code == 200
    assert "Ignored posts" in page.text
    assert page.text.index(older_title) < page.text.index(newer_title)
    assert f'action="{older_path}/unignore"' in page.text
    assert f'action="{newer_path}/unignore"' in page.text
    assert "No ignored posts" in author.client.get("/ignored").text
    assert client.get("/ignored").headers["location"] == "/login"

    unignored = reader.client.post(
        f"{older_path}/unignore", headers={"Referer": f"{BASE_URL}/ignored"}
    )

    assert unignored.status_code == 303
    assert unignored.headers["location"] == "/ignored"
    page_text = reader.client.get("/ignored").text
    assert older_title not in page_text
    assert newer_title in page_text
