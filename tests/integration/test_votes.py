import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import BASE_URL, Member


def _new_post(client: httpx2.Client, *, group: str = "anime") -> str:
    """Submit a text post and return its path without the title segment."""
    response = client.post(
        f"/~{group}/submit",
        data={"title": f"Voted {secrets.token_hex(4)}", "text": "Hi", "tags": ""},
    )
    assert response.status_code == 303
    return response.headers["location"].rpartition("/")[0]


def _post_page(client: httpx2.Client, post_path: str) -> str:
    response = client.get(post_path, follow_redirects=True)
    assert response.status_code == 200
    return response.text


def test_vote_on_post(register: Callable[[], Member], client: httpx2.Client) -> None:
    author, reader = register().client, register().client
    post_path = _new_post(author)
    assert f'action="{post_path}/vote"' in _post_page(reader, post_path)

    assert reader.post(f"{post_path}/vote").status_code == 303
    assert reader.post(f"{post_path}/vote").status_code == 303

    page = _post_page(reader, post_path)
    assert f'action="{post_path}/unvote"' in page
    assert 'aria-label="Vote, 1 vote"' in page
    for other in (author, client):
        page = _post_page(other, post_path)
        assert '<p class="post-vote">1 vote</p>' in page
        assert f'action="{post_path}/vote"' not in page

    assert author.post(f"{post_path}/vote").status_code == 403
    assert '<p class="post-vote">1 vote</p>' in _post_page(client, post_path)

    assert reader.post(f"{post_path}/unvote").status_code == 303
    assert reader.post(f"{post_path}/unvote").status_code == 303

    assert 'aria-label="Vote, 0 votes"' in _post_page(reader, post_path)
    assert 'class="post-vote"' not in _post_page(client, post_path)


def test_vote_on_comment(
    admin_client: httpx2.Client, register: Callable[[], Member], client: httpx2.Client
) -> None:
    author, reader, holder = register().client, register().client, register()
    granted = admin_client.post(
        f"/user/{holder.username}/grants", data={"grants": ["comment.remove"]}
    )
    assert granted.status_code == 303
    post_path = _new_post(author)
    commented = author.post(f"{post_path}/comments", data={"text": "First words", "tags": ""})
    assert commented.status_code == 303
    slug = commented.headers["location"].rpartition("#comment-")[2]
    comment_path = f"{post_path}/comments/{slug}"
    assert f'action="{comment_path}/vote"' in _post_page(reader, post_path)

    assert reader.post(f"{comment_path}/vote").status_code == 303

    page = _post_page(reader, post_path)
    assert f'action="{comment_path}/unvote"' in page
    assert '<button type="submit">Voted (1)</button>' in page
    for other in (author, client):
        page = _post_page(other, post_path)
        assert '<span class="vote-count">1 vote</span>' in page
        assert f'action="{comment_path}/vote"' not in page

    assert author.post(f"{comment_path}/vote").status_code == 403
    assert '<span class="vote-count">1 vote</span>' in _post_page(client, post_path)

    assert reader.post(f"{comment_path}/unvote").status_code == 303

    assert '<button type="submit">Vote</button>' in _post_page(reader, post_path)
    assert 'class="vote-count"' not in _post_page(client, post_path)

    assert reader.post(f"{comment_path}/vote").status_code == 303
    removed = holder.client.post(f"{comment_path}/mod/remove", data={"reason": ""})
    assert removed.status_code == 303

    assert reader.post(f"{comment_path}/vote").status_code == 404
    assert 'class="vote-count"' not in _post_page(client, post_path)

    restored = holder.client.post(f"{comment_path}/mod/restore", data={"reason": ""})
    assert restored.status_code == 303

    assert '<button type="submit">Voted (1)</button>' in _post_page(reader, post_path)
    assert '<span class="vote-count">1 vote</span>' in _post_page(client, post_path)


def test_vote_by_deleted_account(register: Callable[[], Member], client: httpx2.Client) -> None:
    author, reader, voter = register(), register(), register()
    post_path = _new_post(author.client)
    assert reader.client.post(f"{post_path}/vote").status_code == 303
    assert voter.client.post(f"{post_path}/vote").status_code == 303
    assert '<p class="post-vote">2 votes</p>' in _post_page(client, post_path)

    deleted = voter.client.post(
        "/settings/delete-account",
        data={
            "password": voter.password,
            "username": voter.username,
            "content": "keep",
            "messages": "keep",
        },
    )

    assert deleted.status_code == 303
    assert '<p class="post-vote">1 vote</p>' in _post_page(client, post_path)


def test_votes_sort(register: Callable[[], Member]) -> None:
    author, first, second = register().client, register().client, register().client
    # few tests post to ~sports, so earlier runs' voted posts don't fill the first page
    two_votes, no_votes, one_vote = (_new_post(author, group="sports") for _ in range(3))
    for voter, post_path in ((first, two_votes), (second, two_votes), (first, one_vote)):
        assert voter.post(f"{post_path}/vote").status_code == 303

    by_votes = author.get("/~sports?sort=votes&period=24h").text
    by_time = author.get("/~sports?sort=new").text

    assert by_votes.index(two_votes) < by_votes.index(one_vote) < by_votes.index(no_votes)
    assert by_time.index(one_vote) < by_time.index(no_votes) < by_time.index(two_votes)


def test_votes_page(admin_client: httpx2.Client, register: Callable[[], Member]) -> None:
    author, reader, holder = register().client, register().client, register()
    granted = admin_client.post(f"/user/{holder.username}/grants", data={"grants": ["post.remove"]})
    assert granted.status_code == 303
    post_path = _new_post(author)
    commented = author.post(f"{post_path}/comments", data={"text": "First words", "tags": ""})
    assert commented.status_code == 303
    slug = commented.headers["location"].rpartition("#comment-")[2]
    comment_path = f"{post_path}/comments/{slug}"
    post_item = f'<article id="post-item-{post_path.rpartition("/")[2]}"'
    comment_entry = f'<article id="comment-{slug}"'

    assert reader.post(f"{post_path}/vote").status_code == 303
    assert reader.post(f"{comment_path}/vote").status_code == 303

    page = reader.get("/votes").text
    # newest vote first
    assert page.index(comment_entry) < page.index(post_item)
    posts_tab = reader.get("/votes?type=post").text
    assert post_item in posts_tab
    assert f'action="{post_path}/unvote"' in posts_tab
    assert comment_entry not in posts_tab
    comments_tab = reader.get("/votes?type=comment").text
    assert comment_entry in comments_tab
    assert f'action="{comment_path}/unvote"' in comments_tab
    assert post_item not in comments_tab
    assert "<p>No votes</p>" in author.get("/votes").text

    withdrawn = reader.post(
        f"{comment_path}/unvote", headers={"Referer": f"{BASE_URL}/votes?type=comment"}
    )

    assert withdrawn.status_code == 303
    assert withdrawn.headers["location"] == "/votes?type=comment"
    assert "<p>No votes on comments</p>" in reader.get("/votes?type=comment").text
    assert post_item in reader.get("/votes").text

    removed = holder.client.post(f"{post_path}/mod/remove", data={"reason": ""})

    assert removed.status_code == 303
    assert "<p>No votes</p>" in reader.get("/votes").text
