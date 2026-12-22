import re
import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member

CONFIRM_PREFIX = "/settings/email/confirm/"


def _email() -> str:
    return f"it-{secrets.token_hex(4)}@Example.com"


def _recovery_section(client: httpx2.Client) -> str:
    html = client.get("/settings/account").text
    start = html.index('<section class="settings-section" id="recovery">')
    return html[start : html.index("</section>", start)]


def _set_and_confirm(member: Member, mailed_link: Callable[[str, str], str], note: str) -> str:
    email = _email()
    response = member.client.post(
        "/settings/email", data={"email": email, "email_note": note, "password": member.password}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings/account#recovery"
    assert "pending confirmation" in _recovery_section(member.client)

    path = mailed_link(member.username, CONFIRM_PREFIX)
    confirm_page = member.client.get(path)
    assert confirm_page.status_code == 200
    assert "Confirm recovery email" in confirm_page.text
    assert member.client.post(path).status_code == 303
    return email


def test_set_and_confirm_email(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    note = f"note {secrets.token_hex(4)}"

    _set_and_confirm(member, mailed_link, note)

    section = _recovery_section(member.client)
    assert f"Recovery email: set ({note})" in section
    assert "pending confirmation" not in section
    path = mailed_link(member.username, CONFIRM_PREFIX)
    again = member.client.post(path)
    assert again.status_code == 410
    assert "This link has expired or was already used." in again.text


def test_set_email_wrong_password_no_echo(register: Callable[[], Member]) -> None:
    member = register()
    email = _email()

    for headers in ({}, {"HX-Request": "true"}):
        response = member.client.post(
            "/settings/email",
            data={"email": email, "email_note": "work", "password": "wrong password"},
            headers=headers,
        )

        assert response.status_code == 422
        assert "Wrong password." in response.text
        assert email not in response.text
        assert email.lower() not in response.text
    assert "Recovery email: not set" in _recovery_section(member.client)


def test_remove_email(
    register: Callable[[], Member], mailed_link: Callable[[str, str], str]
) -> None:
    member = register()
    _set_and_confirm(member, mailed_link, "")

    response = member.client.post("/settings/email/remove", data={"password": member.password})

    assert response.status_code == 303
    section = _recovery_section(member.client)
    assert "Recovery email: not set" in section
    assert 'action="/settings/email/remove"' not in section


def test_register_with_email_confirm(
    client: httpx2.Client,
    new_invite_code: Callable[[], str],
    mailed_link: Callable[[str, str], str],
) -> None:
    username = f"it-{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(18)
    note = f"note {secrets.token_hex(4)}"
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": password,
        "password_confirm": password,
        "email": _email(),
        "email_note": note,
    }

    response = client.post("/register", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/register/complete?confirm=sent"
    path = mailed_link(username, CONFIRM_PREFIX)
    assert client.post(path).status_code == 303
    login = client.post("/login", data={"username": username, "password": password})
    assert login.status_code == 303
    assert f"Recovery email: set ({note})" in _recovery_section(client)


def test_register_error_no_echo(
    client: httpx2.Client, register: Callable[[], Member], new_invite_code: Callable[[], str]
) -> None:
    taken = register().username
    email = _email()
    password = secrets.token_urlsafe(18)
    data = {
        "invite_code": new_invite_code(),
        "username": taken,
        "password": password,
        "password_confirm": password,
        "email": email,
        "email_note": "work",
    }

    for headers in ({}, {"HX-Request": "true"}):
        response = client.post("/register", data=data, headers=headers)

        assert response.status_code == 422
        assert "already taken" in response.text
        assert 'value="work"' in response.text
        assert email not in response.text
        assert email.lower() not in response.text


def test_check_email_after_change(
    register: Callable[[], Member],
    mailed_link: Callable[[str, str], str],
    run_admin_cli: Callable[..., str],
) -> None:
    member = register()
    first = _set_and_confirm(member, mailed_link, "")
    _set_and_confirm(member, mailed_link, "")

    output = run_admin_cli("check-email", member.username, input=f"{first}\n")

    lines = output.splitlines()
    assert lines[0] == "current: no match"
    assert re.fullmatch(r"old \(\d{4}-\d{2}-\d{2}\): match", lines[1])
    assert first.lower() not in output.lower()
    assert "$argon2" not in output
