from collections.abc import Callable

from tests.integration.conftest import Member


def _set_theme(member: Member, theme: str, action: str) -> None:
    response = member.client.post(
        "/preferences/theme", data={"theme": theme, "action": action, "next": "/"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_theme_account_and_device(register: Callable[[], Member]) -> None:
    member = register()

    _set_theme(member, "dark", "account")
    assert '<html lang="en" data-theme="dark">' in member.client.get("/").text

    _set_theme(member, "light", "device")
    assert '<html lang="en" data-theme="light">' in member.client.get("/").text

    _set_theme(member, "default", "device")
    assert '<html lang="en" data-theme="dark">' in member.client.get("/").text

    # this device follows the OS while the account stays dark
    _set_theme(member, "system", "device")
    assert '<html lang="en">' in member.client.get("/").text

    _set_theme(member, "default", "device")
    assert '<html lang="en" data-theme="dark">' in member.client.get("/").text

    _set_theme(member, "system", "account")
    assert '<html lang="en">' in member.client.get("/").text

    assert member.client.post("/logout").status_code == 303
    assert '<html lang="en">' in member.client.get("/").text


def _set_page_width(member: Member, page_width: str, action: str) -> None:
    response = member.client.post(
        "/preferences/page-width", data={"page_width": page_width, "action": action, "next": "/"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_page_width_account_and_device(register: Callable[[], Member]) -> None:
    member = register()

    _set_page_width(member, "full", "account")
    assert '<html lang="en" data-width="full">' in member.client.get("/").text

    _set_page_width(member, "narrow", "device")
    assert '<html lang="en">' in member.client.get("/").text

    _set_page_width(member, "default", "device")
    assert '<html lang="en" data-width="full">' in member.client.get("/").text

    assert member.client.post("/logout").status_code == 303
    assert '<html lang="en">' in member.client.get("/").text
