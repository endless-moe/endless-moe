import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import BASE_URL, Member

CONFIRM_PREFIX = "/settings/email/confirm/"


def _change(
    member: Member, *, current_password: str | None = None, **form: str
) -> tuple[httpx2.Response, str]:
    """Post the password form from `member.client`; return the response and the new password."""
    new_password = secrets.token_urlsafe(18)
    response = member.client.post(
        "/settings/password",
        data={
            "current_password": member.password if current_password is None else current_password,
            "password": new_password,
            "password_confirm": new_password,
            **form,
        },
    )
    return response, new_password


def _log_in(username: str, password: str) -> int:
    with httpx2.Client(base_url=BASE_URL) as client:
        return client.post("/login", data={"username": username, "password": password}).status_code


def test_change_password_keeps_other_sessions(register: Callable[[], Member]) -> None:
    member = register()
    with httpx2.Client(base_url=BASE_URL) as second:
        login = second.post(
            "/login", data={"username": member.username, "password": member.password}
        )
        assert login.status_code == 303
        response, new_password = _change(member)

        assert response.status_code == 303
        assert response.headers["location"] == "/settings/account#password"
        assert member.client.get("/settings/account").status_code == 200
        assert second.get("/settings/account").status_code == 200
    assert _log_in(member.username, member.password) == 422
    assert _log_in(member.username, new_password) == 303


def test_change_password_ends_other_sessions(register: Callable[[], Member]) -> None:
    member = register()
    with httpx2.Client(base_url=BASE_URL) as second:
        login = second.post(
            "/login", data={"username": member.username, "password": member.password}
        )
        assert login.status_code == 303
        response, _ = _change(member, end_other_sessions="1")

        assert response.status_code == 303
        assert second.get("/settings/account").status_code == 303
        assert member.client.get("/settings/account").status_code == 200


def test_change_password_wrong_current(register: Callable[[], Member]) -> None:
    member = register()

    response, _ = _change(member, current_password="not the password")

    assert response.status_code == 422
    assert "Wrong password." in response.text
    assert _log_in(member.username, member.password) == 303


def test_password_change_cancels_pending_email(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    change = member.client.post(
        "/settings/email",
        data={
            "email": f"it-{secrets.token_hex(4)}@example.com",
            "email_note": "",
            "password": member.password,
        },
    )
    assert change.status_code == 303
    pending = mailed_link(member.username, CONFIRM_PREFIX)

    response, _ = _change(member)

    assert response.status_code == 303
    assert member.client.get(pending).status_code == 410
    assert member.client.post(pending).status_code == 410
    assert "Recovery email: not set" in member.client.get("/settings/account").text


def test_reauth_limit_shared(register: Callable[[], Member]) -> None:
    member = register()
    for _ in range(6):
        wrong = member.client.post(
            "/settings/email",
            data={
                "email": f"it-{secrets.token_hex(4)}@example.com",
                "email_note": "",
                "password": "not the password",
            },
        )
        assert wrong.status_code == 422

    response, _ = _change(member)
    deletion = member.client.post(
        "/settings/delete-account",
        data={"password": member.password, "username": member.username, "content": "keep"},
    )

    assert response.status_code == 429
    assert deletion.status_code == 429
    assert member.client.get("/settings/account").status_code == 200
