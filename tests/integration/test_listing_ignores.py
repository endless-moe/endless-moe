import html
import re
import secrets
from collections.abc import Callable

import httpx2
import pytest

from tests.integration.conftest import Member


def test_ignored_tags_page(register: Callable[[], Member]) -> None:
    reader, other = register().client, register().client
    r = secrets.token_hex(4)
    tag, domain = f"series.{r}", f"{r}.example.com"
    tag_link = f'<a href="/?all_groups=1&amp;tag={tag}">{tag}</a>'
    domain_link = f'<a href="/?all_groups=1&amp;domain={domain}">{domain}</a>'
    for data in ({"tag": tag}, {"domain": domain}, {"tag": tag}):
        ignored = reader.post("/ignored/tags/add", data=data)
        assert ignored.status_code == 303
        assert ignored.headers["location"] == "/ignored/tags"

    page = reader.get("/ignored/tags").text

    assert page.count(tag_link) == 1
    assert page.count(domain_link) == 1
    assert "No ignored tags or domains" in other.get("/ignored/tags").text

    # removing it again succeeds too
    for _ in range(2):
        removed = reader.post("/ignored/tags/remove", data={"tag": tag})
        assert removed.status_code == 303
        assert removed.headers["location"] == "/ignored/tags"
        page = reader.get("/ignored/tags").text
        assert tag_link not in page
        assert domain_link in page


def _submit(client: httpx2.Client, *, link: str = "", tags: str = "") -> str:
    """Post in ~anime and return the title, which is unique."""
    title = f"Ignores post {secrets.token_hex(4)}"
    response = client.post(
        "/~anime/submit",
        data={"title": title, "link": link, "text": "" if link else "Body", "tags": tags},
    )
    assert response.status_code == 303
    return title


def _ignore(client: httpx2.Client, **ignored: str) -> None:
    assert client.post("/ignored/tags/add", data=ignored).status_code == 303


def _listed(client: httpx2.Client, path: str, titles: list[str]) -> list[str]:
    """Return which of `titles` are on the page at `path`."""
    response = client.get(path)
    assert response.status_code == 200
    return [title for title in titles if title in response.text]


def test_ignored_tag(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    r = secrets.token_hex(4)
    hidden = [_submit(other, tags=f"series.{r}"), _submit(other, tags=f"series.{r}.season 2")]
    shown = [_submit(other, tags=f"series.{r}x"), _submit(viewer, tags=f"series.{r}")]

    _ignore(viewer, tag=f"series.{r}")

    assert _listed(viewer, "/~anime?sort=new", hidden + shown) == shown
    assert _listed(other, "/~anime?sort=new", hidden + shown) == hidden + shown


def test_ignored_domain(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    # a letter first, so that the host is a plain name
    r = f"d{secrets.token_hex(4)}"
    hidden = [
        _submit(other, link=f"https://{r}.com/x"),
        _submit(other, link=f"https://blog.{r}.com/x"),
    ]
    shown = [_submit(other, link=f"https://x{r}.com/x"), _submit(other)]

    _ignore(viewer, domain=f"{r}.com")

    assert _listed(viewer, "/~anime?sort=new", hidden + shown) == shown


def test_viewing_ignored(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    r = secrets.token_hex(4)
    both = _submit(other, tags=f"series.re:{r}\nseries.other {r}")
    only_viewed = _submit(other, tags=f"series.re:{r}")
    _ignore(viewer, tag=f"series.re:{r}")
    _ignore(viewer, tag=f"series.other {r}")

    assert _listed(viewer, "/~anime?sort=new", [both, only_viewed]) == []
    # `re <r>` and `re:<r>` match the same posts
    viewed = f"/~anime?tag=series.re+{r}"
    assert _listed(viewer, viewed, [both, only_viewed]) == [only_viewed]


def test_unfiltered(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    r = secrets.token_hex(4)
    tagged = _submit(other, tags=f"series.{r}")
    ignored = _submit(other)
    listing = other.get("/~anime?sort=new").text
    link = re.search(rf'<a href="(/~anime/[^/"]+)[^"]*">{ignored}</a>', listing)
    assert link is not None
    assert viewer.post(f"{link.group(1)}/ignore").status_code == 303
    _ignore(viewer, tag=f"series.{r}")

    for path in ("/~anime", "/"):
        assert _listed(viewer, f"{path}?sort=new", [tagged, ignored]) == []
        assert _listed(viewer, f"{path}?sort=new&unfiltered=1", [tagged, ignored]) == [tagged]


def _submit_toggle(client: httpx2.Client, path: str, label: str) -> None:
    """Submit the button `label` in the filter line at `path`. It leads back to `path`."""
    page = client.get(path).text
    form = re.search(r'<form class="filter-ignore-control".*?</form>', page, re.DOTALL)
    assert form is not None
    assert f">{label}</button>" in form.group()
    action = re.search(r' action="([^"]*)"', form.group())
    field = re.search(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', form.group())
    assert action is not None
    assert field is not None
    response = client.post(
        action.group(1),
        data={field.group(1): html.unescape(field.group(2))},
        headers={"referer": str(client.base_url.join(path))},
    )
    assert response.status_code == 303
    assert response.headers["location"] == path


def test_ignore_from_listing(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    tag = f"series.{secrets.token_hex(4)}"
    title = _submit(other, tags=tag)
    filtered = f"/~anime?tag={tag}"

    _submit_toggle(viewer, filtered, "Ignore")

    assert _listed(viewer, filtered, [title]) == [title]
    assert _listed(viewer, "/~anime?sort=new", [title]) == []

    _submit_toggle(viewer, filtered, "Unignore")

    assert _listed(viewer, "/~anime?sort=new", [title]) == [title]


def test_ignore_other_spelling(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    r = secrets.token_hex(4)
    title = _submit(other, tags=f"series.re:{r}")
    _ignore(viewer, tag=f"series.re:{r}")

    # `re <r>` and `re:<r>` match the same posts
    _submit_toggle(viewer, f"/~anime?tag=series.re+{r}", "Unignore")

    assert _listed(viewer, "/~anime?sort=new", [title]) == [title]
    assert "No ignored tags or domains" in viewer.get("/ignored/tags").text


@pytest.mark.parametrize("host", ["www.www.{r}.com", "{r}.com."], ids=["double www", "dot"])
def test_ignore_other_host_spelling(register: Callable[[], Member], host: str) -> None:
    viewer, other = register().client, register().client
    r = f"d{secrets.token_hex(4)}"
    spelled = host.format(r=r)
    hidden = [_submit(other, link=f"https://{h}/x") for h in (spelled, f"{r}.com")]
    shown = _submit(other, link=f"https://x{r}.com/x")

    _submit_toggle(viewer, f"/~anime?domain={spelled}", "Ignore")

    assert _listed(viewer, "/~anime?sort=new", [*hidden, shown]) == [shown]
    assert _listed(viewer, f"/~anime?sort=new&domain={r}.com", [*hidden, shown]) == hidden


def _page_link(page: str, rel: str) -> str:
    match = re.search(rf'<a href="([^"]*)" rel="{rel}">', page)
    assert match is not None
    # the listing links are query-only
    return "/~anime" + html.unescape(match.group(1))


def test_ignore_paging(register: Callable[[], Member]) -> None:
    viewer, other = register().client, register().client
    tag = f"series.{secrets.token_hex(4)}"
    # one more than fits on a page
    visible = [_submit(other) for _ in range(13)]
    hidden = _submit(other, tags=tag)
    visible += [_submit(other) for _ in range(13)]
    _ignore(viewer, tag=tag)

    first = viewer.get("/~anime?sort=new").text
    second = viewer.get(_page_link(first, "next")).text
    back = viewer.get(_page_link(second, "prev")).text

    pages = [
        re.findall(r"Ignores post [0-9a-f]{8}(?=</a>)", page) for page in (first, second, back)
    ]
    newest_first = visible[::-1]
    assert pages[0] == newest_first[:25]
    # older posts of other tests can follow
    assert pages[1][0] == newest_first[25]
    assert pages[2] == newest_first[:25]
    assert hidden not in first + second + back
    assert 'rel="prev"' not in back
