import html
import re
import secrets
from collections.abc import Callable

import httpx2
import pytest

from tests.integration.conftest import Member


def _submit(client: httpx2.Client, *, link: str = "", tags: str = "") -> str:
    """Post in ~anime and return the title, which is unique."""
    title = f"Filter post {secrets.token_hex(4)}"
    response = client.post(
        "/~anime/submit",
        data={"title": title, "link": link, "text": "" if link else "Body", "tags": tags},
    )
    assert response.status_code == 303
    return title


def _found(client: httpx2.Client, path: str, title: str, **query: str) -> bool:
    # an empty dict would remove the query that `path` already has
    response = client.get(path, params=query or None)
    assert response.status_code == 200
    return title in response.text


# `{r}` is replaced with a random part so that runs don't find each other's posts
@pytest.mark.parametrize(
    ("tag", "finds", "misses"),
    [
        (
            "series.{r}.season 2",
            ["series.{r}", "series.{r}.season 2"],
            ["{r}", "series.{r}.season 3"],
        ),
        ("series.re:{r}", ["series.re:{r}", "series.re {r}"], ["series.re{r}"]),
        ("series.葬送{r}", ["series.葬送{r}"], ["series.進撃{r}"]),
    ],
    ids=["sub-tags", "punctuation", "japanese"],
)
def test_tag_filter(member: httpx2.Client, tag: str, finds: list[str], misses: list[str]) -> None:
    r = secrets.token_hex(4)
    title = _submit(member, tags=tag.format(r=r))

    found = {
        value: _found(member, "/~anime", title, tag=value.format(r=r)) for value in finds + misses
    }

    assert found == dict.fromkeys(finds, True) | dict.fromkeys(misses, False)


def test_domain_includes_subdomains(member: httpx2.Client) -> None:
    # a letter first, so that the host is a plain name
    r = f"d{secrets.token_hex(4)}"
    title = _submit(member, link=f"https://blog.{r}.com/x")

    found = {
        domain: _found(member, "/~anime", title, domain=domain)
        for domain in (f"{r}.com", f"blog.{r}.com", f"log.{r}.com", f"x{r}.com")
    }

    assert found == {
        f"{r}.com": True,
        f"blog.{r}.com": True,
        f"log.{r}.com": False,
        f"x{r}.com": False,
    }


def _href(page: str, label: str) -> str:
    """Return the target of the first link in `page` with exactly the text `label`."""
    match = re.search(rf'<a href="([^"]*)">{re.escape(html.escape(label))}</a>', page)
    assert match is not None
    return html.unescape(match.group(1))


@pytest.mark.parametrize("tag", ["series.{r}", "series.a&b=c #1 100%+{r}", "spoiler.{r}"])
def test_shown_tag_finds_post(member: httpx2.Client, tag: str) -> None:
    value = tag.format(r=secrets.token_hex(4))
    title = _submit(member, tags=value)
    listing = member.get("/~anime?sort=new").text
    post_page = member.get(_href(listing, title)).text

    assert _found(member, _href(listing, value), title)
    assert _found(member, _href(post_page, value), title)


# the domain shown comes from Python and the one searched from SQL, so this checks that they agree
@pytest.mark.parametrize(
    "link",
    [
        "https://{r}.com/x",
        "https://www.{r}.com/",
        # there's only one dot, so "www" isn't a prefix
        "https://www.d{r}/",
        "https://www.www.{r}.com/",
        "https://{r}.com./x",
        "http://{r}.com:8080/?q=http://b.com",
        "https://日本{r}.jp/",
        "http://[2001:db8::{r}]/",
    ],
    ids=["plain", "www", "www name", "double www", "trailing dot", "port", "punycode", "ipv6"],
)
def test_shown_domain_finds_post(member: httpx2.Client, link: str) -> None:
    # 1 to f, so that the IPv6 address has no leading zero to drop
    r = "".join(secrets.choice("123456789abcdef") for _ in range(4))
    title = _submit(member, link=link.format(r=r))
    listing = member.get("/~anime?sort=new").text
    item = listing[listing.index(title) :]
    match = re.search(r'<span class="post-domain">\(<a href="([^"]*)">', item)
    assert match is not None

    assert _found(member, html.unescape(match.group(1)), title)


def test_long_host(member: httpx2.Client) -> None:
    r = secrets.token_hex(4)
    longest = f"{r}a.{'a.' * 120}com"
    assert len(longest) == 253
    # _submit checks that the post is saved
    _submit(member, link=f"http://{longest}/")

    refused = member.post(
        "/~anime/submit",
        data={"title": "Long host", "link": f"http://a{longest}/", "text": "", "tags": ""},
    )

    assert refused.status_code == 422
    assert "The domain in a link may not exceed 253 characters." in refused.text


def test_all_groups(register: Callable[[], Member]) -> None:
    author, reader = register().client, register().client
    assert reader.post("/~anime/unsubscribe").status_code == 303
    tag = f"series.{secrets.token_hex(4)}"
    title = _submit(author, tags=tag)

    assert _found(reader, "/", title, tag=tag, all_groups="1")
    assert not _found(reader, "/", title, tag=tag)


def _page_link(page: str, rel: str) -> str:
    match = re.search(rf'<a href="([^"]*)" rel="{rel}">', page)
    assert match is not None
    # the listing links are query-only
    return "/~anime" + html.unescape(match.group(1))


def test_filter_paging(member: httpx2.Client) -> None:
    tag = f"series.{secrets.token_hex(4)}"
    # one more than fits on a page
    tagged = [_submit(member, tags=tag) for _ in range(13)]
    untagged = _submit(member)
    tagged += [_submit(member, tags=tag) for _ in range(13)]

    first = member.get("/~anime", params={"sort": "new", "tag": tag}).text
    second = member.get(_page_link(first, "next")).text
    back = member.get(_page_link(second, "prev")).text

    pages = [re.findall(r"Filter post [0-9a-f]{8}(?=</a>)", page) for page in (first, second, back)]
    newest_first = tagged[::-1]
    assert pages == [newest_first[:25], newest_first[25:], newest_first[:25]]
    assert untagged not in first + second
    assert 'rel="prev"' not in back
