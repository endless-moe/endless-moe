import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member

RESTRICTED = "Only approved users can post in this group."


def _submit(client: httpx2.Client, title: str) -> httpx2.Response:
    return client.post("/~anime.episodes/submit", data={"title": title, "text": "Body"})


def test_member_refused(register: Callable[[], Member]) -> None:
    member = register().client
    title = f"Episode {secrets.token_hex(4)}"

    assert member.get("/~anime.episodes/submit").status_code == 403
    assert _submit(member, title).status_code == 403

    group_page = member.get("/~anime.episodes").text
    assert RESTRICTED in group_page
    assert 'href="/~anime.episodes/submit"' not in group_page
    assert title not in group_page
    # the parent group isn't restricted
    parent_page = member.get("/~anime").text
    assert RESTRICTED not in parent_page
    assert 'href="/~anime/submit"' in parent_page


def test_grant_allows_posting(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    poster, commenter = register(), register()
    title = f"Episode {secrets.token_hex(4)}"
    grants_url = f"/user/{poster.username}/grants"
    granted = admin_client.post(grants_url, data={"grants": "post.restricted"})
    assert granted.status_code == 303

    assert poster.client.get("/~anime.episodes/submit").status_code == 200
    submitted = _submit(poster.client, title)

    assert submitted.status_code == 303
    group_page = poster.client.get("/~anime.episodes").text
    assert title in group_page
    assert 'href="/~anime.episodes/submit"' in group_page

    # commenting needs only an account
    post_url = submitted.headers["location"].rpartition("/")[0]
    text = f"Comment {secrets.token_hex(4)}"
    comment = commenter.client.post(f"{post_url}/comments", data={"text": text})
    assert comment.status_code == 303
    post_page = commenter.client.get(submitted.headers["location"]).text
    assert text in post_page
    assert RESTRICTED in post_page

    # the grant can go while the form is open
    assert admin_client.post(grants_url).status_code == 303
    late_title = f"Episode {secrets.token_hex(4)}"
    assert _submit(poster.client, late_title).status_code == 403
    assert late_title not in poster.client.get("/~anime.episodes").text


def test_announcements(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    assert register().client.get("/~meta.announcements/submit").status_code == 403
    assert admin_client.get("/~meta.announcements/submit").status_code == 200
