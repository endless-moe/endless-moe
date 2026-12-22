import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import BASE_URL, Member

CONFIRM_PREFIX = "/settings/email/confirm/"
RESET_PREFIX = "/password-reset/"
SENT = "If that username has that recovery email, a reset link is on its way."


def _set_email(member: Member, mailed_link: Callable[[str, str], str]) -> str:
    email = f"it-{secrets.token_hex(4)}@example.com"
    response = member.client.post(
        "/settings/email", data={"email": email, "email_note": "", "password": member.password}
    )
    assert response.status_code == 303
    assert member.client.post(mailed_link(member.username, CONFIRM_PREFIX)).status_code == 303
    return email


def _log_in(username: str, password: str) -> int:
    with httpx2.Client(base_url=BASE_URL) as client:
        return client.post("/login", data={"username": username, "password": password}).status_code


def test_reset_flow(register: Callable[[], Member], mailed_link: Callable[[str, str], str]) -> None:
    member = register()
    email = _set_email(member, mailed_link)
    member.client.post("/logout")
    client = member.client

    request = client.post(
        "/password-reset", data={"username": member.username.upper(), "email": email.upper()}
    )

    assert request.status_code == 303
    assert request.headers["location"] == "/password-reset/sent"
    assert SENT in client.get("/password-reset/sent").text
    path = mailed_link(member.username, RESET_PREFIX)
    assert client.get(path).status_code == 200
    new_password = secrets.token_urlsafe(18)
    reset = client.post(path, data={"password": new_password, "password_confirm": new_password})
    assert reset.status_code == 303
    assert reset.headers["location"] == "/"
    settings = client.get("/settings/account")
    assert settings.status_code == 200
    assert member.username in settings.text

    assert _log_in(member.username, member.password) == 422
    assert _log_in(member.username, new_password) == 303
    again = client.post(path, data={"password": new_password, "password_confirm": new_password})
    assert again.status_code == 410
    assert "This link has expired or was already used." in again.text


def test_reset_wrong_email_same_page(
    register: Callable[[], Member],
    mailed_link: Callable[[str, str], str],
    mails: Callable[[str], list[str]],
) -> None:
    member = register()
    email = _set_email(member, mailed_link)
    member.client.post("/logout")

    wrong = member.client.post(
        "/password-reset",
        data={"username": member.username, "email": f"other-{secrets.token_hex(4)}@example.com"},
    )
    right = member.client.post(
        "/password-reset", data={"username": member.username, "email": email}
    )

    assert (wrong.status_code, wrong.headers["location"], wrong.text) == (
        right.status_code,
        right.headers["location"],
        right.text,
    )
    path = mailed_link(member.username, RESET_PREFIX)
    resets = [mail for mail in mails(member.username) if RESET_PREFIX in mail]
    assert len(resets) == 1
    assert path in resets[0]


def _reset(
    client: httpx2.Client,
    member: Member,
    email: str,
    mailed_link: Callable[[str, str], str],
    **form: str,
) -> None:
    """Request a reset from `client` and use the link."""
    client.post("/password-reset", data={"username": member.username, "email": email})
    new_password = secrets.token_urlsafe(18)
    reset = client.post(
        mailed_link(member.username, RESET_PREFIX),
        data={"password": new_password, "password_confirm": new_password, **form},
    )
    assert reset.status_code == 303


def test_reset_ends_other_sessions(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    email = _set_email(member, mailed_link)
    with httpx2.Client(base_url=BASE_URL) as second:
        login = second.post(
            "/login", data={"username": member.username, "password": member.password}
        )
        assert login.status_code == 303

        with httpx2.Client(base_url=BASE_URL) as third:
            _reset(third, member, email, mailed_link, end_other_sessions="1")

            assert member.client.get("/settings/account").status_code == 303
            assert second.get("/settings/account").status_code == 303
            assert third.get("/settings/account").status_code == 200


def test_reset_keeps_other_sessions(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    email = _set_email(member, mailed_link)
    with httpx2.Client(base_url=BASE_URL) as second:
        login = second.post(
            "/login", data={"username": member.username, "password": member.password}
        )
        assert login.status_code == 303

        with httpx2.Client(base_url=BASE_URL) as third:
            _reset(third, member, email, mailed_link)

        assert second.get("/settings/account").status_code == 200


def test_reset_cancels_pending_email(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    email = _set_email(member, mailed_link)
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
    member.client.post("/logout")

    with httpx2.Client(base_url=BASE_URL) as third:
        _reset(third, member, email, mailed_link)

    assert member.client.get(pending).status_code == 410
    assert member.client.post(pending).status_code == 410


def test_password_change_cancels_reset_link(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    email = _set_email(member, mailed_link)
    with httpx2.Client(base_url=BASE_URL) as other:
        other.post("/password-reset", data={"username": member.username, "email": email})
    path = mailed_link(member.username, RESET_PREFIX)
    new_password = secrets.token_urlsafe(18)

    change = member.client.post(
        "/settings/password",
        data={
            "current_password": member.password,
            "password": new_password,
            "password_confirm": new_password,
        },
    )

    assert change.status_code == 303
    assert member.client.get(path).status_code == 410
