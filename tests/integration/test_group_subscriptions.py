import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import BASE_URL, Member


def test_new_user_subscribed_to_every_group(register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    title = f"Rewatch {secrets.token_hex(4)}"

    response = author.client.post(
        "/~anime.rewatches/submit", data={"title": title, "text": "Body", "tags": ""}
    )

    assert response.status_code == 303
    assert title in reader.client.get("/").text
    # a group page lists only the subgroups the viewer subscribes to
    assert title in reader.client.get("/~anime").text


def test_all_subgroups_links(client: httpx2.Client, register: Callable[[], Member]) -> None:
    reader = register().client

    subscribed = reader.get("/~anime").text
    assert '<a href="?" aria-current="page">Subscribed</a>' in subscribed
    assert '<a href="?all_subgroups=1">All</a>' in subscribed
    all_subgroups = reader.get("/~anime?all_subgroups=1")
    assert all_subgroups.status_code == 200
    assert '<a href="?">Subscribed</a>' in all_subgroups.text
    assert '<a href="?all_subgroups=1" aria-current="page">All</a>' in all_subgroups.text
    assert reader.get("/~anime?all_subgroups=yes").status_code == 404
    # hidden for a group without subgroups, and logged out
    assert "listing-subgroups" not in reader.get("/~manga").text
    assert "listing-subgroups" not in client.get("/~anime").text


def test_groups_page(client: httpx2.Client, register: Callable[[], Member]) -> None:
    logged_out = client.get("/groups")
    assert logged_out.status_code == 200
    assert '<a href="/~anime.rewatches">~anime.rewatches</a>' in logged_out.text
    assert "subscription-control" not in logged_out.text

    # a new user is subscribed to every group
    page = register().client.get("/groups").text
    assert page.count(">Unsubscribe</button>") == logged_out.text.count('<a href="/~')
    assert ">Subscribe</button>" not in page


def test_unsubscribe_and_subscribe(register: Callable[[], Member]) -> None:
    author, reader = register(), register()
    title = f"Rewatch {secrets.token_hex(4)}"
    submitted = author.client.post(
        "/~anime.rewatches/submit", data={"title": title, "text": "Body", "tags": ""}
    )
    assert submitted.status_code == 303
    from_groups = {"Referer": f"{BASE_URL}/groups"}

    unsubscribed = reader.client.post("/~anime.rewatches/unsubscribe", headers=from_groups)

    assert unsubscribed.status_code == 303
    assert unsubscribed.headers["location"] == "/groups"
    assert 'action="/~anime.rewatches/subscribe"' in reader.client.get("/groups").text
    assert title not in reader.client.get("/").text
    assert title not in reader.client.get("/~anime").text
    assert title in reader.client.get("/~anime?all_subgroups=1").text
    # the group's own page lists its posts without a subscription
    group_page = reader.client.get("/~anime.rewatches").text
    assert title in group_page
    assert 'action="/~anime.rewatches/subscribe"' in group_page

    # a non-canonical path acts on the canonical group
    subscribed = reader.client.post("/~Anime.Rewatches/subscribe")

    assert subscribed.status_code == 303
    assert subscribed.headers["location"] == "/~anime.rewatches"
    assert title in reader.client.get("/").text
    assert title in reader.client.get("/~anime").text


def test_subscribe_logged_out_and_unknown_group(
    client: httpx2.Client, register: Callable[[], Member]
) -> None:
    assert client.post("/~anime/subscribe").headers["location"] == "/login"
    assert register().client.post("/~nosuchgroup/subscribe").status_code == 404


def test_sidebar(client: httpx2.Client, register: Callable[[], Member]) -> None:
    logged_out = client.get("/").text
    assert 'href="/groups"' in logged_out
    assert "Subscriptions" not in logged_out

    logged_in = register().client.get("/").text
    assert "<summary>Subscriptions</summary>" in logged_in
    assert '<a href="/~anime">~anime</a>' in logged_in
