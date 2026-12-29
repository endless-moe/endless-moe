import re
import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member


def _suggest(client: httpx2.Client, q: str) -> list[str]:
    response = client.get("/tags/suggest", params={"q": q})
    assert response.status_code == 200
    tags: list[str] = response.json()["tags"]
    return tags


def test_suggest_titles_in_use(register: Callable[[], Member]) -> None:
    author, other = register().client, register().client
    unique = secrets.token_hex(4)
    # the characters after the space have a meaning in LIKE patterns
    title = f"{unique} 100%_\\a, b"
    # normalizing turns "_" into a space
    saved = f"{unique} 100% \\a, b"
    created = author.post(
        "/~anime/submit",
        data={"title": f"Suggest post {unique}", "text": "Hi", "tags": f"series.{title}"},
    )
    assert created.status_code == 303
    base = created.headers["location"].rpartition("/")[0]

    assert _suggest(other, f"series.{unique[:6]}") == [f"series.{saved}"]
    assert _suggest(other, f"spoiler.{unique[:6]}") == [f"spoiler.{saved}"]
    # matches in the middle of a title too, with "%" and "\" taken literally
    assert _suggest(other, f"series.{saved[2:]}") == [f"series.{saved}"]
    assert _suggest(other, f"series.{unique[:4]}%{unique[6:]}") == []

    assert author.post(f"{base}/delete").status_code == 303
    assert _suggest(other, f"series.{unique[:6]}") == []
    assert _suggest(other, f"spoiler.{unique[:6]}") == []


def test_suggest_leaves_out_retired(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author = register().client
    parent = f"it{secrets.token_hex(4)}"
    retired = f"{parent}.old"
    for path in (parent, retired):
        added = admin_client.post("/mod/tags", data={"path": path, "any_subtag": "1"})
        assert added.status_code == 303
    created = author.post(
        "/~anime/submit",
        data={
            "title": f"Suggest post {parent}",
            "text": "Hi",
            "tags": f"{retired}\n{retired}.part\n{parent}.older",
        },
    )
    assert created.status_code == 303
    assert _suggest(author, f"{parent}.") == [
        retired,
        f"{retired}.part",
        f"{parent}.older",
    ]

    slug = re.search(
        rf'action="/mod/tags/(\w+)" aria-label="{re.escape(retired)}"',
        admin_client.get("/mod/tags").text,
    )
    assert slug is not None
    assert admin_client.post(f"/mod/tags/{slug.group(1)}/retire").status_code == 303

    # "older" only starts with the same text
    assert _suggest(author, f"{parent}.") == [f"{parent}.older"]


def test_suggest_logged_out(client: httpx2.Client) -> None:
    assert client.get("/tags/suggest", params={"q": "series."}).status_code == 401
