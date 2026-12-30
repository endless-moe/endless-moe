import os
import secrets
import time
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member

ROLE = '<dd class="user-role"><a href="/moderators">'
# has to match the stack. the default is the value in compose.yaml
EDIT_GRACE_SECONDS = float(os.environ.get("EDIT_GRACE_SECONDS", "3"))


def _role(client: httpx2.Client, username: str) -> str | None:
    """Return the role shown on `username`'s page, or `None`."""
    text = client.get(f"/user/{username}").text
    if ROLE not in text:
        return None
    start = text.index(ROLE) + len(ROLE)
    return text[start : text.index("</a></dd>", start)]


def test_admin_grants_edit_tags(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    target, viewer = register(), register()

    response = admin_client.post(
        f"/user/{target.username}/grants", data={"grants": "post.edit_tags"}
    )

    assert response.status_code == 303
    assert _role(viewer.client, target.username) == "Trusted user"
    assert _role(target.client, target.username) == "Trusted user"


def test_everything_shows_moderator(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    target = register()

    response = admin_client.post(
        f"/user/{target.username}/grants", data={"grants": ["all", "post.edit_title"]}
    )

    assert response.status_code == 303
    assert _role(admin_client, target.username) == "Moderator"
    page = admin_client.get(f"/user/{target.username}").text
    assert 'value="post.edit_title" checked disabled' in page


def test_admin_shows_admin_role(admin_username: str, register: Callable[[], Member]) -> None:
    assert _role(register().client, admin_username) == "Admin"


def test_grants_refused_for_member(register: Callable[[], Member]) -> None:
    member, target = register(), register()

    response = member.client.post(f"/user/{target.username}/grants", data={"grants": "all"})

    assert response.status_code == 403
    assert _role(member.client, target.username) is None


def test_grants_on_admin_refused(admin_client: httpx2.Client, admin_username: str) -> None:
    response = admin_client.post(f"/user/{admin_username}/grants", data={"grants": "all"})

    assert response.status_code == 403
    assert _role(admin_client, admin_username) == "Admin"


def test_grants_cleared(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    target = register()
    admin_client.post(f"/user/{target.username}/grants", data={"grants": "all"})
    assert _role(admin_client, target.username) == "Moderator"

    response = admin_client.post(f"/user/{target.username}/grants")

    assert response.status_code == 303
    assert _role(admin_client, target.username) is None


def _new_post(client: httpx2.Client, title: str, tags: str) -> str:
    """Submit a text post to ~anime and return its path."""
    response = client.post("/~anime/submit", data={"title": title, "text": "Hi", "tags": tags})
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def test_tag_edit_pins_and_bars(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author, holder = register(), register()
    post_path = _new_post(author.client, f"Grants post {secrets.token_hex(4)}", "news\nmerch")
    admin_client.post(f"/user/{holder.username}/grants", data={"grants": "post.edit_tags"})
    unlisted = f"it{secrets.token_hex(4)}"

    edited = holder.client.post(
        f"{_slugless(post_path)}/mod-edit",
        data={"tags": f"merch\nspoilers\n{unlisted}", "reason": "marked"},
    )
    assert edited.status_code == 303
    assert (
        f'<li><a href="/~anime?tag={unlisted}">{unlisted}</a></li>'
        in author.client.get(post_path).text
    )

    # refused in the grace period too because pins and bars always apply to the author
    dropped = author.client.post(
        f"{_slugless(post_path)}/edit", data={"text": "Hi", "tags": "merch"}
    )
    assert dropped.status_code == 422
    assert "Tag &#34;spoiler&#34; was added by a moderator" in dropped.text
    dropped_unlisted = author.client.post(
        f"{_slugless(post_path)}/edit", data={"text": "Hi", "tags": "merch\nspoilers"}
    )
    assert dropped_unlisted.status_code == 422
    assert f"Tag &#34;{unlisted}&#34; was added by a moderator" in dropped_unlisted.text
    re_added = author.client.post(
        f"{_slugless(post_path)}/edit",
        data={"text": "Hi", "tags": f"merch\nspoilers\n{unlisted}\nnews"},
    )
    assert re_added.status_code == 422
    assert "Tag &#34;news&#34; was removed by a moderator" in re_added.text
    page = author.client.get(post_path).text
    assert f"can't be removed: spoiler, {unlisted}.</p>" in page


def test_title_edit_needs_grant(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author, holder = register(), register()
    post_path = _new_post(author.client, f"Grants post {secrets.token_hex(4)}", "")
    url = f"{_slugless(post_path)}/mod-edit"
    new_title = f"Fixed title {secrets.token_hex(4)}"

    assert holder.client.post(url, data={"title": new_title}).status_code == 403

    admin_client.post(f"/user/{holder.username}/grants", data={"grants": "post.edit_title"})
    edited = holder.client.post(url, data={"title": new_title})

    assert edited.status_code == 303
    new_path = edited.headers["location"]
    assert new_path != post_path
    moved = author.client.get(post_path)
    assert moved.status_code == 302
    assert moved.headers["location"] == new_path
    assert new_title in author.client.get(new_path).text


def test_grant_removed_refuses_open_form(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author, holder = register(), register()
    post_path = _new_post(author.client, f"Grants post {secrets.token_hex(4)}", "news")
    admin_client.post(f"/user/{holder.username}/grants", data={"grants": "post.edit_tags"})
    assert "/mod-edit" in holder.client.get(post_path).text

    admin_client.post(f"/user/{holder.username}/grants")
    response = holder.client.post(f"{_slugless(post_path)}/mod-edit", data={"tags": "y"})

    assert response.status_code == 403
    assert "/mod-edit" not in holder.client.get(post_path).text


def test_author_with_title_grant_uses_author_form(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author = register()
    post_path = _new_post(author.client, f"Grants post {secrets.token_hex(4)}", "")
    admin_client.post(f"/user/{author.username}/grants", data={"grants": "post.edit_title"})
    new_title = f"Fixed title {secrets.token_hex(4)}"
    time.sleep(EDIT_GRACE_SECONDS)

    refused = author.client.post(f"{_slugless(post_path)}/mod-edit", data={"title": new_title})
    assert refused.status_code == 403

    edited = author.client.post(
        f"{_slugless(post_path)}/edit", data={"title": new_title, "text": "Hi", "tags": ""}
    )
    assert edited.status_code == 303
    page = author.client.get(edited.headers["location"]).text
    assert new_title in page
    assert "grant-edit-control" not in page
