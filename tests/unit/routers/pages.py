"""Request data, shared markup and helpers that cut out parts of a page."""

from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from httpx2 import Response

from endless_moe.data.posts import PostPage
from endless_moe.models import Post
from endless_moe.models.audit_event import Origin
from endless_moe.services.posts import GroupListing

HTMX = {"HX-Request": "true"}
# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")
LISTING_BACK = "/~anime?sort=new&period=7d"
BOOKMARKS_BACK = "/bookmarks?type=post&after=1734567890123456"
VOTES_BACK = "/votes?type=post&after=1734567890123456"
# pages that list comments as entries
ENTRY_PAGES = [
    "/bookmarks?type=comment&after=1734567890123456",
    "/votes?type=comment&after=1734567890123456",
    "/user/SomeOne?type=comment&after=1734567890123456",
]
ITEM_START = '<article id="post-item-abc123" class="post-listing-item">'


def referer(path: str) -> dict[str, str]:
    """Return the Referer header of a request sent from `path` on this site."""
    return {"referer": f"http://testserver{path}"}


LISTING_HTMX = {**HTMX, **referer(LISTING_BACK)}


def page_part(html: str, start: str, end: str) -> str:
    """Return `html` from the first `start` until the next `end`, which isn't included."""
    begin = html.index(start)
    return html[begin : html.index(end, begin + len(start))]


def page_header(html: str) -> str:
    return page_part(html, '<header id="site-header">', "</header>")


def post_article(html: str) -> str:
    start = html.index('<article id="post"')
    return html[start : html.index("</article>", start)]


def post_actions(html: str) -> str:
    article = post_article(html)
    start = article.find('<div class="actions">')
    return "" if start == -1 else article[start:]


def mod_tools(html: str) -> str:
    """Return the post's Mod menu, the last control in its actions row."""
    start = html.index('<details class="post-mod-menu" name="actions-post">')
    return html[start : html.index("</article>", start)]


def form_part(html: str, form_id: str) -> str:
    """Return the form with id `form_id` in `html` without its closing tag."""
    form = html[html.index(f'<form id="{form_id}"') :]
    return form[: form.index("</form>")]


def preview_body(html: str, field_id: str) -> str:
    """Return the content of the markdown preview of the field `field_id`."""
    start = f'id="{field_id}-preview-body" hx-ignore>'
    return page_part(html, start, "</div>").removeprefix(start)


def hx_form(action: str) -> str:
    """Return the form_attrs macro's attributes for a form posting to `action`."""
    return (
        f'hx-post="{action}" hx-target="this" hx-swap="outerHTML" hx-status:4xx="swap:none"'
        ' hx-status:5xx="swap:none" hx-status:422="swap:outerHTML"'
        ' hx-status:429="swap:outerHTML" hx-disable="find [type=submit]"'
    )


def post_vote_form(count: int, *, voted: bool) -> str:
    """Return the vote button's form for post abc123 in ~anime."""
    action = f"/~anime/abc123/{'unvote' if voted else 'vote'}"
    noun = "vote" if count == 1 else "votes"
    return (
        f'<form class="post-vote" method="post" action="{action}" {hx_form(action)}>\n'
        f'  <button id="post-vote-abc123" class="btn{" btn-primary" if voted else ""}"'
        f' type="submit" aria-pressed="{"true" if voted else "false"}"'
        f' aria-label="Vote, {count} {noun}"><span class="post-vote-count">{count}</span>'
        f" <span>{noun}</span></button>\n</form>"
    )


def comment_vote_form(label: str, *, voted: bool) -> str:
    """Return the vote button's form for comment cmt123 on post abc123 in ~anime."""
    action = f"/~anime/abc123/comments/cmt123/{'unvote' if voted else 'vote'}"
    return (
        f'<form class="vote-control" method="post" action="{action}" {hx_form(action)}>\n'
        f'  <button type="submit">{label}</button>\n</form>'
    )


def filter_toggle(field: str, value: str, *, ignored: bool, error: str = "") -> str:
    """
    Return the Ignore or Unignore form of a filtered listing on one line with single spaces.

    `value` and `error` are HTML.
    """
    action = "/ignored/tags/remove" if ignored else "/ignored/tags/add"
    return (
        f'<form class="filter-ignore-control" method="post" action="{action}" {hx_form(action)}>'
        f' <input type="hidden" name="{field}" value="{value}">'
        f' <button class="btn" type="submit">{"Unignore" if ignored else "Ignore"}</button>'
        f"{error} </form>"
    )


def listing_row(client: TestClient, post_service: MagicMock, post: Post) -> str:
    """Return the item's actions row on the ~anime listing at LISTING_BACK, or "" if none."""
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )
    text = client.get(LISTING_BACK).text
    item = text[text.index('class="post-listing-item">') :]
    item = item[: item.index("</article>")]
    return item[item.index('<div class="actions">') :] if '<div class="actions">' in item else ""


def listing_item(response: Response) -> str:
    """Check that `response` replaces a listing item for htmx and return its text."""
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post-item-abc123"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith(ITEM_START)
    assert "<html" not in response.text
    return response.text


def comments_section(html: str) -> str:
    start = html.index('<section class="comments"')
    return html[start : html.index("</section>", start)]


def comment_actions(html: str, slug: str) -> str:
    start = html.index(f'<article id="comment-{slug}"')
    return html[start : html.index("</article>", start)]
