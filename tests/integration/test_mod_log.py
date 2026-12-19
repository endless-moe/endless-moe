import os
import re
import secrets
import time
from collections.abc import Callable

import httpx2

from tests.integration.conftest import BASE_URL, Member

# the stack's edit grace period; defaults to compose.yaml's
EDIT_GRACE_SECONDS = float(os.environ.get("EDIT_GRACE_SECONDS", "3"))
# the stack's purge retention; defaults to compose.yaml's
PURGE_RETENTION_SECONDS = float(os.environ.get("PURGE_RETENTION_SECONDS", "3"))
MOD_LOG_LINK = '<a class="logged-in-user-mod-log" href="/mod/log">Moderation log</a>'


def _new_post(client: httpx2.Client, title: str, tags: str = "") -> str:
    """Submit a text post to ~anime and return its path."""
    response = client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Hi", "tags": tags}
    )
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _grant(admin_client: httpx2.Client, username: str, *grants: str) -> None:
    response = admin_client.post(f"/user/{username}/grants", data={"grants": list(grants)})
    assert response.status_code == 303


def _flat(html: str) -> str:
    """Return `html` with each run of whitespace made one space."""
    return " ".join(html.split())


def _post_log(html: str) -> str:
    start = html.index('<section id="post-log"')
    return html[start : html.index("</section>", start)]


def test_post_log_shows_tag_edit(
    admin_client: httpx2.Client, register: Callable[[], Member], client: httpx2.Client
) -> None:
    author, holder = register(), register()
    post_path = _new_post(author.client, f"Log post {secrets.token_hex(4)}", "news\nx")
    _grant(admin_client, holder.username, "post.edit_tags")
    reason = f"marked {secrets.token_hex(4)}"

    edited = holder.client.post(
        f"{_slugless(post_path)}/mod-edit", data={"tags": "x\nspoilers", "reason": reason}
    )
    assert edited.status_code == 303

    description = "added tag &#39;spoiler&#39; and removed tag &#39;news&#39;"
    for viewer in (author.client, client):
        log = _flat(_post_log(viewer.get(post_path).text))
        assert "Post log (1)" in log
        assert holder.username in log
        assert "(OP)" not in log
        assert description in log
        # the reason is internal: only the moderation log shows it
        assert reason not in log
    mod_log = _flat(holder.client.get("/mod/log").text)
    assert f'{holder.username}</a> <span class="log-description">{description}</span>' in mod_log
    assert f"Reason: {reason}" in mod_log


def test_author_tag_edit_logged_after_grace(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author = register().client
    title = f"Log post {secrets.token_hex(4)}"
    post_path = _new_post(author, title, "a")
    edit_url = f"{_slugless(post_path)}/edit"

    assert author.post(edit_url, data={"text": "Hi", "tags": "a\nb"}).status_code == 303
    assert "Post log" not in author.get(post_path).text

    # started after the post was created, so the grace period is over when it ends
    time.sleep(EDIT_GRACE_SECONDS)
    assert author.post(edit_url, data={"text": "Hi", "tags": "a\nb\nc"}).status_code == 303

    log = _flat(_post_log(author.get(post_path).text))
    assert "Post log (1)" in log
    assert "(OP)" in log
    assert "added tag &#39;c&#39;" in log
    assert title not in admin_client.get("/mod/log").text


def test_purge_blanks_log_values(
    admin_client: httpx2.Client,
    register: Callable[[], Member],
    run_admin_cli: Callable[..., str],
) -> None:
    author, holder = register(), register()
    old_title = f"Old title {secrets.token_hex(4)}"
    new_title = f"New title {secrets.token_hex(4)}"
    post_path = _new_post(author.client, old_title)
    _grant(admin_client, holder.username, "post.edit_title")
    edited = holder.client.post(f"{_slugless(post_path)}/mod-edit", data={"title": new_title})
    assert edited.status_code == 303
    assert old_title in admin_client.get("/mod/log").text

    deleted = author.client.post(f"{_slugless(post_path)}/delete")
    assert deleted.status_code == 303
    time.sleep(PURGE_RETENTION_SECONDS)
    run_admin_cli("purge-deleted")

    mod_log = _flat(admin_client.get("/mod/log").text)
    line = f'{holder.username}</a> <span class="log-description">changed the title</span>'
    assert line in mod_log
    assert old_title not in mod_log
    assert new_title not in mod_log


def test_mod_log_partial_grant(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, tagger, titler, member = register(), register(), register(), register()
    post_path = _new_post(author.client, f"Log post {secrets.token_hex(4)}", "a")
    _grant(admin_client, tagger.username, "post.edit_tags")
    _grant(admin_client, titler.username, "post.edit_title")
    title = f"Retitled {secrets.token_hex(4)}"
    mod_edit = f"{_slugless(post_path)}/mod-edit"
    assert titler.client.post(mod_edit, data={"title": title}).status_code == 303
    assert tagger.client.post(mod_edit, data={"tags": "a\nb"}).status_code == 303

    tagger_view = tagger.client.get("/mod/log")
    assert tagger_view.status_code == 200
    assert tagger.username in tagger_view.text
    assert titler.username not in tagger_view.text
    assert "gave the grant" not in tagger_view.text
    admin_view = admin_client.get("/mod/log").text
    assert tagger.username in admin_view
    assert titler.username in admin_view
    assert "gave the grant" in admin_view
    assert member.client.get("/mod/log").status_code == 403


def test_holder_pages_after_user_reload(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    holder = register()
    _grant(admin_client, holder.username, "post.edit_tags")

    # no invites left: the full settings page renders after the generate locked the user
    refused = holder.client.post("/settings/invites")
    assert refused.status_code == 422
    assert MOD_LOG_LINK in refused.text

    response = admin_client.post(
        f"/user/{holder.username}/invites", data={"invites_available": "2"}
    )
    assert response.status_code == 303
    swapped = holder.client.post("/settings/invites", headers={"HX-Request": "true"})
    assert swapped.status_code == 200
    generated = holder.client.post("/settings/invites")
    assert generated.status_code == 303
    assert MOD_LOG_LINK in holder.client.get(generated.headers["location"]).text


STUB = "changed the title (details removed by an admin)"


def _redact_slugs(html: str) -> list[str]:
    """Return the post log entry slugs of the redact forms in `html`, in page order."""
    return re.findall(r'action="/mod/post-log/([^/"]+)/redact"', html)


def test_redaction_removes_values_everywhere(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author, holder = register(), register()
    token = secrets.token_hex(4)
    old_title, new_title = f"old words {token}", f"new words {token}"
    post_path = _new_post(author.client, old_title)
    _grant(admin_client, holder.username, "all")
    mod_edit = f"{_slugless(post_path)}/mod-edit"
    assert holder.client.post(mod_edit, data={"title": new_title}).status_code == 303
    edited = holder.client.post(mod_edit, data={"title": f"third title {token}"})
    assert edited.status_code == 303
    post_path = edited.headers["location"]

    # newest first: the last form is the first edit's
    first_entry = _redact_slugs(admin_client.get(post_path).text)[-1]
    redacted = admin_client.post(f"/mod/post-log/{first_entry}/redact", data={"reason": "PII"})
    assert redacted.status_code == 303
    assert redacted.headers["location"] == post_path

    for page in (admin_client.get(post_path).text, admin_client.get("/mod/log").text):
        assert old_title not in page
    assert STUB in _flat(_post_log(admin_client.get(post_path).text))
    mod_log = _flat(holder.client.get("/mod/log").text)
    assert f'{holder.username}</a> <span class="log-description">{STUB}</span>' in mod_log
    assert "removed the details of a log entry" in mod_log
    assert old_title not in mod_log


def test_redact_from_mod_log(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, holder = register(), register()
    old_title = f"Log post {secrets.token_hex(4)}"
    post_path = _new_post(author.client, old_title)
    _grant(admin_client, holder.username, "post.edit_title")
    new_title = f"Retitled {secrets.token_hex(4)}"
    edited = holder.client.post(f"{_slugless(post_path)}/mod-edit", data={"title": new_title})
    assert edited.status_code == 303
    entry = _redact_slugs(admin_client.get(edited.headers["location"]).text)[0]
    # the moderation log's form posts the same entry
    assert entry in _redact_slugs(admin_client.get("/mod/log").text)

    redacted = admin_client.post(
        f"/mod/post-log/{entry}/redact", headers={"referer": f"{BASE_URL}/mod/log"}
    )

    assert redacted.status_code == 303
    assert redacted.headers["location"] == "/mod/log"
    mod_log = _flat(admin_client.get("/mod/log").text)
    assert f'{holder.username}</a> <span class="log-description">{STUB}</span>' in mod_log
    # the new title is the post's current one, in the entry's post link
    assert old_title not in mod_log


def test_redact_refused_for_moderator(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author, holder = register(), register()
    post_path = _new_post(author.client, f"Log post {secrets.token_hex(4)}", "a")
    _grant(admin_client, holder.username, "all")
    assert (
        holder.client.post(f"{_slugless(post_path)}/mod-edit", data={"tags": "b"}).status_code
        == 303
    )
    entry = _redact_slugs(admin_client.get(post_path).text)[0]
    # holders of "all" get no control and are refused
    assert "redact-control" not in holder.client.get(post_path).text

    assert holder.client.post(f"/mod/post-log/{entry}/redact").status_code == 403
    assert "added tag &#39;b&#39;" in _post_log(admin_client.get(post_path).text)


def test_redact_twice(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, holder = register(), register()
    post_path = _new_post(author.client, f"Log post {secrets.token_hex(4)}", "a")
    _grant(admin_client, holder.username, "post.edit_tags")
    assert (
        holder.client.post(f"{_slugless(post_path)}/mod-edit", data={"tags": "b"}).status_code
        == 303
    )
    entry = _redact_slugs(admin_client.get(post_path).text)[0]

    for _ in range(2):
        response = admin_client.post(f"/mod/post-log/{entry}/redact")
        assert response.status_code == 303
        assert response.headers["location"] == post_path

    redactions = _flat(admin_client.get("/mod/log").text).count(
        f'removed the details of a log entry</span> on <a class="log-post" href="{post_path}">'
    )
    assert redactions == 1
