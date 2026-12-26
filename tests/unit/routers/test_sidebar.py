import re
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.posts import PostPage
from endless_moe.models import Group, Post
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services.posts import GroupListing
from endless_moe.templating import templates


def _menus() -> object:
    return templates.env.get_template("macros/sidebar_menus.html").module


def _nav(text: str, label: str) -> str:
    start = text.index(f'<nav class="sidebar-menu" aria-label="{label}">')
    return text[start : text.index("</nav>", start)]


def _log_in(client: TestClient, auth: MagicMock, **fields: object) -> Viewer:
    viewer = Viewer(
        id=7,
        username="MyUser",
        is_admin=bool(fields.get("is_admin", False)),
        grants=frozenset(fields.get("grants", ())),  # type: ignore[call-overload]
        ban=fields.get("ban"),  # type: ignore[arg-type]
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    return viewer


@pytest.mark.parametrize(
    ("path", "current"),
    [
        ("/user/MyUser", "/user/MyUser"),
        ("/bookmarks", "/bookmarks"),
        ("/ignored", "/ignored"),
        ("/notifications", "/notifications"),
        ("/messages", "/messages"),
        ("/messages/mods", "/messages"),
        ("/messages/to/Other", "/messages"),
        ("/settings/display", "/settings/display"),
        ("/settings/account", "/settings/account"),
        ("/settings/password", "/settings/account"),
        ("/settings/email", "/settings/account"),
        ("/settings/email/remove", "/settings/account"),
        ("/settings/delete-account", "/settings/account"),
        ("/settings/email/confirm/token", "/settings/account"),
        ("/invites", "/invites"),
    ],
)
def test_user_menu_current(path: str, current: str) -> None:
    assert str(_menus().user_menu_current(path, "MyUser")) == current  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/~anime",
        "/user/Other",
        "/user/MyUser/invite-tree",
        "/user/MyUserX",
        "/messagesx",
        "/settings",
        "/mod/log",
        "/mod/bans/Other",
    ],
)
def test_user_menu_current_none(path: str) -> None:
    assert str(_menus().user_menu_current(path, "MyUser")) == ""  # type: ignore[attr-defined]


def test_regular_sidebar_trimmed(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/").text

    assert '<a class="logged-in-user-username" href="/user/MyUser">MyUser</a>' in text
    assert '<a class="logged-in-user-notifications" href="/notifications">' in text
    assert '<a class="logged-in-user-messages" href="/messages">' in text
    for gone in (
        'href="/settings/display"',
        'href="/bookmarks"',
        'href="/ignored"',
        'action="/logout"',
        'aria-label="User menu"',
        'aria-label="Moderation"',
    ):
        assert gone not in text


def test_regular_sidebar_counts(
    client: TestClient,
    auth: MagicMock,
    notification_service: MagicMock,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
    report_service: MagicMock,
) -> None:
    _log_in(client, auth, is_admin=True)
    notification_service.unread_count.return_value = 1
    conversation_service.unread_count.return_value = 2
    modmail_service.unread_count.return_value = 3
    report_service.open_count.return_value = 4

    text = client.get("/").text

    assert (
        '<a class="logged-in-user-notifications" href="/notifications">Notifications</a>'
        ' <span class="unread-count">1</span>'
    ) in text
    assert (
        '<a class="logged-in-user-messages" href="/messages">Messages</a>'
        ' <span class="unread-count">2</span>'
    ) in text
    moderation = _nav(text, "Moderation")
    assert (
        '<a href="/mod/mail">Modmail</a> <span class="unread-count unread-count-mod">3</span>'
    ) in moderation
    assert (
        '<a href="/mod/reports">Reports</a> <span class="unread-count unread-count-mod">4</span>'
    ) in moderation
    assert '<a href="/mod">Mod tools</a>' in moderation
    assert 'href="/mod/log"' not in moderation
    assert 'aria-current="page"' not in moderation
    assert (
        text.index('class="logged-in-user"')
        < text.index('aria-label="Moderation"')
        < text.index('class="sidebar-subscriptions"')
    )


def test_user_menu_on_personal_page(
    client: TestClient, logged_in: Viewer, notification_service: MagicMock
) -> None:
    notification_service.unread_count.return_value = 5

    text = client.get("/notifications").text

    menu = _nav(text, "User menu")
    assert "<h2>Profile</h2>" in menu
    assert "<h2>Inbox</h2>" in menu
    assert "<h2>Settings</h2>" in menu
    assert "<h2>Account</h2>" not in menu
    assert '<a href="/user/MyUser">Your posts</a>' in menu
    assert '<a href="/bookmarks">Bookmarks</a>' in menu
    assert '<a href="/ignored">Ignored posts</a>' in menu
    assert (
        '<a href="/notifications" aria-current="page">Notifications</a>'
        ' <span class="unread-count">5</span>'
    ) in menu
    assert '<a href="/messages">Messages</a>' in menu
    assert '<a href="/settings/display">Display</a>' in menu
    assert '<a href="/settings/account">Account</a>' in menu
    settings_group, last_group = menu.split("<h2>Settings</h2>")[1].split("</ul>")[:2]
    assert '<a href="/settings/account">Account</a>' in settings_group
    assert 'href="/invites"' not in settings_group
    assert '<ul class="sidebar-menu-unheaded">' in last_group
    assert '<a href="/invites">Invites</a>' in last_group
    assert 'action="/logout"' in last_group
    assert menu.count('aria-current="page"') == 1
    assert 'class="logged-in-user"' not in text
    assert '<div class="site-header-context"><a href="/user/MyUser">MyUser</a></div>' in text


def test_header_context_empty_off_user_menu(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/").text

    assert '<div class="site-header-context"></div>' in text


def test_mod_section_on_mod_page(client: TestClient, auth: MagicMock) -> None:
    _log_in(client, auth, is_admin=True)

    text = client.get("/mod/log").text

    moderation = _nav(text, "Moderation")
    assert '<a href="/mod/mail">Modmail</a>' in moderation
    assert '<a href="/mod/reports">Reports</a>' in moderation
    assert '<a href="/mod">Mod tools</a>' in moderation
    assert 'href="/mod/log"' not in moderation
    assert 'aria-current="page"' not in moderation
    assert 'class="logged-in-user"' in text
    assert 'aria-label="User menu"' not in text


def test_mod_section_grant_holder_sees_mod_tools_only(client: TestClient, auth: MagicMock) -> None:
    _log_in(client, auth, grants={Grant.POST_REMOVE})

    moderation = _nav(client.get("/").text, "Moderation")

    assert "<h2>Moderation</h2>" in moderation
    assert '<a href="/mod">Mod tools</a>' in moderation
    assert 'href="/mod/mail"' not in moderation
    assert 'href="/mod/reports"' not in moderation


def test_mod_section_hidden_when_banned(client: TestClient, auth: MagicMock) -> None:
    _log_in(client, auth, grants={Grant.POST_REMOVE}, ban=ViewerBan(id=1, expires_at=None))

    assert 'aria-label="Moderation"' not in client.get("/").text


def test_mod_section_absent_for_member(client: TestClient, logged_in: Viewer) -> None:
    assert 'aria-label="Moderation"' not in client.get("/").text


def test_moderators_link_for_member(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/").text

    assert '<a class="sidebar-moderators" href="/moderators">Moderators</a>' in text
    assert text.index('class="sidebar-modmail"') < text.index('class="sidebar-moderators"')


def test_moderators_link_for_banned(client: TestClient, auth: MagicMock) -> None:
    _log_in(client, auth, ban=ViewerBan(id=1, expires_at=None))

    assert 'class="sidebar-moderators"' in client.get("/").text


def test_moderators_link_logged_out(client: TestClient) -> None:
    assert "sidebar-moderators" not in client.get("/").text


def _subscriptions(text: str) -> str:
    start = text.index('<details class="sidebar-subscriptions" open>')
    return text[start : text.index("</details>", start)]


@pytest.mark.parametrize("path", ["/", "/notifications"])
def test_subscriptions_section(
    client: TestClient, group_service: MagicMock, logged_in: Viewer, path: str
) -> None:
    group_service.subscribed_paths.return_value = frozenset({"manga", "anime.episodes", "anime"})

    text = client.get(path).text

    section = _subscriptions(text)
    assert "<summary>Subscriptions</summary>" in section
    # closes the list on narrow screens
    assert '<script src="http://testserver/static/js/sidebar.js" defer></script>' in text
    assert re.findall(r'<a href="([^"]*)">([^<]*)</a>', section) == [
        ("/~anime", "~anime"),
        ("/~anime.episodes", "~anime.episodes"),
        ("/~manga", "~manga"),
        ("/groups", "Browse groups"),
    ]
    assert (
        '<li><a href="/~anime">~anime</a>'
        '<ul><li><a href="/~anime.episodes">~anime.episodes</a></li></ul></li>'
    ) in re.sub(r">\s+<", "><", section)
    assert text.index('class="sidebar-subscriptions"') < text.index('class="sidebar-modmail"')


def test_subscriptions_section_empty(client: TestClient, logged_in: Viewer) -> None:
    section = _subscriptions(client.get("/").text)

    assert re.findall(r'<a href="([^"]*)">', section) == ["/groups"]


def test_subscriptions_section_banned(
    client: TestClient, group_service: MagicMock, banned: Viewer
) -> None:
    group_service.subscribed_paths.return_value = frozenset({"anime"})

    text = client.get("/").text

    assert '<a href="/~anime">~anime</a>' in _subscriptions(text)
    assert "sidebar-submit" not in text


SUBMIT_LINK = '<a class="sidebar-submit" href="/~anime/submit">Submit a post</a>'
RESTRICTED = "Only approved users can post in this group."


@pytest.fixture(params=["group page", "post page"])
def group_context_path(
    request: pytest.FixtureRequest, post_service: MagicMock, make_post: Callable[..., Post]
) -> Callable[[bool], str]:
    """Return a function that sets whether ~anime is restricted and returns the page's path."""

    def build(restricted: bool) -> str:
        group = Group(id=1, path="anime", restricted=restricted)
        if request.param == "group page":
            post_service.group_page.return_value = GroupListing(
                group, PostPage([], None), has_subgroups=False
            )
            return "/~anime"
        post = make_post()
        post.group = group
        post_service.post.return_value = post
        return post.url_path

    return build


@pytest.mark.parametrize(
    ("restricted", "grants"), [(False, frozenset()), (True, frozenset({Grant.POST_RESTRICTED}))]
)
def test_submit_link(
    client: TestClient,
    auth: MagicMock,
    group_context_path: Callable[[bool], str],
    restricted: bool,
    grants: frozenset[Grant],
) -> None:
    _log_in(client, auth, grants=grants)

    text = client.get(group_context_path(restricted)).text

    assert SUBMIT_LINK in text
    assert RESTRICTED not in text
    assert text.index('class="sidebar-submit"') < text.index('class="sidebar-subscriptions"')


def test_submit_restricted_message(
    client: TestClient, logged_in: Viewer, group_context_path: Callable[[bool], str]
) -> None:
    text = client.get(group_context_path(True)).text

    assert f'<p class="sidebar-submit-restricted">{RESTRICTED}</p>' in text
    assert 'class="sidebar-submit"' not in text


@pytest.mark.parametrize("restricted", [False, True])
def test_submit_block_absent_for_banned(
    client: TestClient,
    banned: Viewer,
    group_context_path: Callable[[bool], str],
    restricted: bool,
) -> None:
    assert "sidebar-submit" not in client.get(group_context_path(restricted)).text


@pytest.mark.parametrize("restricted", [False, True])
def test_submit_block_absent_logged_out(
    client: TestClient, group_context_path: Callable[[bool], str], restricted: bool
) -> None:
    assert "sidebar-submit" not in client.get(group_context_path(restricted)).text


@pytest.mark.parametrize("path", ["/", "/groups", "/~anime/submit"])
def test_submit_block_absent_off_group_pages(
    client: TestClient, logged_in: Viewer, path: str
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert "sidebar-submit" not in response.text
