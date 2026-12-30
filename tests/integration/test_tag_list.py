import re
import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member


def _row(client: httpx2.Client, path: str) -> tuple[str, str]:
    """Return the slug and the HTML of the row for `path` on the tags page."""
    response = client.get("/mod/tags")
    assert response.status_code == 200
    for row in re.findall(r'<li class="report-reason-row.*?</li>', response.text, re.S):
        if f'aria-label="{path}"' in row:
            slug = re.search(r'id="tag-(\w+)"', row)
            assert slug is not None
            return slug.group(1), row
    raise AssertionError(f"{path} isn't on the page")


def _change(client: httpx2.Client, url: str, data: dict[str, str] | None = None) -> None:
    response = client.post(url, data=data)
    assert response.status_code == 303
    assert response.headers["location"] == "/mod/tags"


def test_manage_tags(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    holder = register()
    client = holder.client
    # unique because tags can't be deleted
    root = f"it{secrets.token_hex(4)}"
    subtag = f"{root}.short film"

    assert client.get("/mod/tags").status_code == 403
    assert client.post("/mod/tags", data={"path": root}).status_code == 403
    granted = admin_client.post(f"/user/{holder.username}/grants", data={"grants": "tags.manage"})
    assert granted.status_code == 303

    missing_parent = client.post("/mod/tags", data={"path": subtag})
    assert missing_parent.status_code == 422
    assert f"Add &#34;{root}&#34; first." in missing_parent.text

    _change(client, "/mod/tags", {"path": root.upper(), "hue": "75"})
    _change(client, "/mod/tags", {"path": f"{root}.Short_Film"})
    root_slug, _ = _row(client, root)
    subtag_slug, row = _row(client, subtag)
    assert f"Color from {root}" in row

    again = client.post("/mod/tags", data={"path": root})
    assert again.status_code == 422
    assert f"&#34;{root}&#34; is already on the list." in again.text

    _change(client, f"/mod/tags/{subtag_slug}", {"description": "Edited description"})
    assert 'value="Edited description"' in _row(client, subtag)[1]

    _change(client, f"/mod/tags/{root_slug}/retire")
    assert '<p class="retired-label">Retired</p>' in _row(client, root)[1]
    assert f"Retired with {root}" in _row(client, subtag)[1]

    _change(client, f"/mod/tags/{root_slug}/restore")
    assert "retired-label" not in _row(client, root)[1]
    assert "retired-label" not in _row(client, subtag)[1]

    log = client.get("/mod/log").text
    for line in (
        f"added the tag &#34;{root}&#34;",
        f"added the tag &#34;{subtag}&#34;",
        f"edited the tag &#34;{subtag}&#34;",
        f"retired the tag &#34;{root}&#34;",
        f"restored the tag &#34;{root}&#34;",
    ):
        assert log.count(line) == 1


def test_post_tag_colors(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    holder, author = register(), register().client
    root = f"it{secrets.token_hex(4)}"
    granted = admin_client.post(f"/user/{holder.username}/grants", data={"grants": "tags.manage"})
    assert granted.status_code == 303
    _change(holder.client, "/mod/tags", {"path": root})
    _change(holder.client, "/mod/tags", {"path": f"{root}.sub"})
    slug, _ = _row(holder.client, root)
    created = author.post(
        "/~anime/submit",
        data={"title": f"Tag color post {root}", "text": "Hi", "tags": f"{root}.sub"},
    )
    assert created.status_code == 303
    post_path = created.headers["location"]
    base = post_path.rpartition("/")[0]
    assert f'<li><a href="/~anime?tag={root}.sub">{root}.sub</a></li>' in author.get(post_path).text

    _change(holder.client, f"/mod/tags/{slug}", {"hue": "255"})
    comment = author.post(f"{base}/comments", data={"text": "Hi", "tags": "nsfw"})
    assert comment.status_code == 303

    page = author.get(post_path).text
    assert f'<li class="tag-hue-255"><a href="/~anime?tag={root}.sub">{root}.sub</a></li>' in page
    assert '<li class="tag-nsfw">nsfw</li>' in page
    assert (
        f'<li class="tag-hue-255"><a href="/~anime?sort=new&amp;tag={root}.sub">{root}.sub</a></li>'
    ) in author.get("/~anime?sort=new").text


def test_post_tags_checked(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    holder, author = register(), register().client
    root = f"it{secrets.token_hex(4)}"
    granted = admin_client.post(f"/user/{holder.username}/grants", data={"grants": "tags.manage"})
    assert granted.status_code == 303
    _change(holder.client, "/mod/tags", {"path": root})
    slug, _ = _row(holder.client, root)
    data = {"title": f"Tag list post {secrets.token_hex(4)}", "text": "Hi", "tags": root.upper()}

    created = author.post("/~anime/submit", data=data)
    assert created.status_code == 303
    post_path = created.headers["location"]
    base = post_path.rpartition("/")[0]
    assert f'<li><a href="/~anime?tag={root}">{root}</a></li>' in author.get(post_path).text

    _change(holder.client, f"/mod/tags/{slug}/retire")
    refused = author.post("/~anime/submit", data=data)
    assert refused.status_code == 422
    assert f"Tag &#34;{root}&#34; isn&#39;t on the tag list." in refused.text
    # the post already has the tag, so it can still be edited
    edited = author.post(f"{base}/edit", data={"text": "Changed words", "tags": root})
    assert edited.status_code == 303
    page = author.get(post_path).text
    assert "Changed words" in page
    assert f'<li><a href="/~anime?tag={root}">{root}</a></li>' in page

    mod_only = author.post("/~anime/submit", data=data | {"tags": "ama"})
    assert mod_only.status_code == 422
    assert "Only moderators can add the tag &#34;ama&#34;." in mod_only.text
    comment = author.post(f"{base}/comments", data={"text": "Hi", "tags": "news"})
    assert comment.status_code == 422
    assert "Comments can only have spoiler and NSFW tags." in comment.text
