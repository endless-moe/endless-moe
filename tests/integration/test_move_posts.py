import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import BASE_URL, Member

MOVED_LINE = "moved the post from ~anime to ~manga"


class Cast(NamedTuple):
    """A: author. B: moves posts. C: another member."""

    a: Member
    b: Member
    c: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c = register(), register(), register()
    _grant(admin_client, b.username, "post.move")
    return Cast(a, b, c)


def _grant(admin_client: httpx2.Client, username: str, *grants: str) -> None:
    """Replace the user's grants with `grants`."""
    response = admin_client.post(f"/user/{username}/grants", data={"grants": list(grants)})
    assert response.status_code == 303


def _title() -> str:
    return f"Move {secrets.token_hex(4)}"


def _new_post(client: httpx2.Client, title: str) -> str:
    """Submit a text post to ~anime and return its titled path."""
    response = client.post("/~anime/submit", data={"title": title, "text": "Body"})
    assert response.status_code == 303
    return response.headers["location"]


def _move(
    client: httpx2.Client,
    post_path: str,
    group: str,
    reason: str = "",
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    return client.post(
        f"{post_path.rpartition('/')[0]}/mod/move",
        data={"group": group, "reason": reason},
        headers=headers,
    )


def _in_manga(post_path: str) -> str:
    return post_path.replace("/~anime/", "/~manga/")


def _post_log(html: str) -> str:
    start = html.index('<section id="post-log"')
    return " ".join(html[start : html.index("</section>", start)].split())


def test_move(cast: Cast, client: httpx2.Client) -> None:
    title = _title()
    old = _new_post(cast.a.client, title)
    reason = f"about a manga {secrets.token_hex(4)}"

    moved = _move(cast.b.client, old, "manga", reason)

    assert moved.status_code == 303
    new = moved.headers["location"]
    assert new == _in_manga(old)
    assert title in client.get("/~manga?sort=new").text
    assert title not in client.get("/~anime?sort=new").text
    redirect = client.get(old)
    assert redirect.status_code == 302
    assert redirect.headers["location"] == new

    page = cast.c.client.get(new).text
    log = _post_log(page)
    assert "a moderator" in log
    assert MOVED_LINE in log
    assert reason not in page
    assert cast.b.username not in page
    mod_log = cast.b.client.get("/mod/log").text
    assert reason in mod_log
    assert MOVED_LINE in mod_log
    assert title not in cast.a.client.get("/notifications").text


def test_move_back(cast: Cast, client: httpx2.Client) -> None:
    title = _title()
    old = _new_post(cast.a.client, title)
    new = _move(cast.b.client, old, "manga").headers["location"]
    # one client follows both redirects, like a browser would
    assert client.get(old, follow_redirects=True).url.path == httpx2.URL(BASE_URL + new).path

    assert _move(cast.b.client, new, "anime").headers["location"] == old

    for path in (old, new):
        page = client.get(path, follow_redirects=True)
        assert page.status_code == 200
        assert title in page.text


@pytest.mark.parametrize("action", ["move", "remove"])
def test_new_comment_marks_kept(admin_client: httpx2.Client, cast: Cast, action: str) -> None:
    _grant(admin_client, cast.b.username, "post.move", "post.remove")
    path = _new_post(cast.a.client, _title())
    cast.b.client.get(path)
    commented = cast.c.client.post(
        f"{path.rpartition('/')[0]}/comments", data={"text": "news", "tags": ""}
    )
    assert commented.status_code == 303
    assert "comment-new" in cast.b.client.get(path).text

    referer = {"Referer": BASE_URL + path}
    acted = cast.b.client.post(
        f"{path.rpartition('/')[0]}/mod/{action}",
        data={"group": "manga", "reason": ""},
        headers=referer,
    )

    assert acted.status_code == 303
    page = cast.b.client.get(acted.headers["location"], headers=referer, follow_redirects=True)
    assert page.url.path != path
    assert "comment-new" in page.text


def test_move_own_post(cast: Cast) -> None:
    path = _new_post(cast.b.client, _title())

    assert _move(cast.b.client, path, "manga").headers["location"] == _in_manga(path)
    # the author is named, with or without the grant to move posts
    log = _post_log(cast.c.client.get(_in_manga(path)).text)
    assert cast.b.username in log
    assert MOVED_LINE in log


def test_move_needs_grant(cast: Cast) -> None:
    path = _new_post(cast.a.client, _title())

    assert _move(cast.a.client, path, "manga").status_code == 403

    page = cast.a.client.get(path)
    assert page.status_code == 200
    assert "/mod/move" not in page.text


def test_move_to_restricted_group(admin_client: httpx2.Client, cast: Cast) -> None:
    path = _new_post(cast.a.client, _title())
    option = '<option value="meta.announcements">'

    assert option not in cast.b.client.get(path).text
    assert _move(cast.b.client, path, "meta.announcements").status_code == 403
    assert cast.a.client.get(path).status_code == 200

    _grant(admin_client, cast.b.username, "post.move", "post.restricted")
    assert option in cast.b.client.get(path).text
    moved = _move(cast.b.client, path, "meta.announcements")
    assert moved.status_code == 303
    assert moved.headers["location"].startswith("/~meta.announcements/")


def test_move_unknown_group(cast: Cast) -> None:
    path = _new_post(cast.a.client, _title())

    assert _move(cast.b.client, path, "nosuchgroup").status_code == 404
    assert cast.a.client.get(path).status_code == 200


def test_move_from_queue_keeps_report(admin_client: httpx2.Client, cast: Cast) -> None:
    _grant(admin_client, cast.b.username, "post.move", "reports")
    path = _new_post(cast.a.client, _title())
    reasons = re.findall(
        r'name="reasons" type="checkbox" value="([^"]+)"', cast.c.client.get(path).text
    )
    reported = cast.c.client.post(
        f"{path.rpartition('/')[0]}/report", data={"reasons": reasons[:1], "text": ""}
    )
    assert reported.status_code == 200
    link = '<a href="{}">View in place</a>'
    assert link.format(path) in cast.b.client.get("/mod/reports").text

    moved = _move(cast.b.client, path, "manga", headers={"Referer": f"{BASE_URL}/mod/reports"})

    assert moved.status_code == 303
    assert moved.headers["location"] == "/mod/reports"
    queue = cast.b.client.get("/mod/reports").text
    assert link.format(_in_manga(path)) in queue
    assert link.format(path) not in queue
