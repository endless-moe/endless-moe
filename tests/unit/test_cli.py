import io
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from endless_moe import cli
from endless_moe.config import get_settings
from endless_moe.data.users import UserNotFound
from endless_moe.models import User
from endless_moe.services.admins import AdminInvalid, ReservationInvalid
from endless_moe.services.purging import AuditPurgeCounts, PurgeCounts

PASSWORD = "mai waifu"

_PATCHED = (
    "create_admin",
    "set_admin",
    "reserve_username",
    "purge_deleted_content",
    "purge_audit_log",
    "create_engine",
    "create_session_factory",
    "getpass",
)


@dataclass
class Calls:
    """The functions `cli` calls, each replaced by an autospecced mock."""

    create_admin: MagicMock
    set_admin: MagicMock
    reserve_username: MagicMock
    purge_deleted_content: MagicMock
    purge_audit_log: MagicMock
    create_engine: MagicMock
    create_session_factory: MagicMock
    getpass: MagicMock
    engine: MagicMock
    session: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, session: MagicMock) -> Calls:
    mocks = {name: create_autospec(getattr(cli, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(cli, name, mock)
    engine = create_autospec(AsyncEngine, instance=True)
    # the session factory's result is used only as `async with factory() as session`
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    calls = Calls(**mocks, engine=engine, session=session)
    calls.create_engine.return_value = engine
    calls.create_session_factory.return_value = factory
    calls.create_admin.return_value = User(id=7, username="MyUser", is_admin=True)
    calls.set_admin.return_value = User(id=7, username="MyUser")
    calls.getpass.return_value = PASSWORD
    calls.purge_deleted_content.return_value = PurgeCounts(
        posts=2, comments=5, post_edits=3, comment_edits=4
    )
    calls.purge_audit_log.return_value = AuditPurgeCounts(scrubbed=8, deleted=3)
    return calls


def test_create_admin_prompts_twice(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["create-admin", "MyUser"]) == 0

    assert [c.args for c in calls.getpass.call_args_list] == [
        ("Password: ",),
        ("Confirm password: ",),
    ]
    calls.create_admin.assert_awaited_once_with(calls.session, username="MyUser", password=PASSWORD)
    assert capsys.readouterr().out == "Created admin MyUser.\n"


def test_create_admin_mismatch(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    calls.getpass.side_effect = [PASSWORD, "something else"]

    assert cli.main(["create-admin", "MyUser"]) == 1

    calls.create_admin.assert_not_awaited()
    calls.create_engine.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "Passwords don't match.\n"


def test_create_admin_password_stdin(calls: Calls, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("pass word here\n"))

    assert cli.main(["create-admin", "--password-stdin", "MyUser"]) == 0

    calls.getpass.assert_not_called()
    calls.create_admin.assert_awaited_once_with(
        calls.session, username="MyUser", password="pass word here"
    )


def test_create_admin_password_stdin_keeps_spaces(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(" pass word \n"))

    assert cli.main(["create-admin", "--password-stdin", "MyUser"]) == 0

    calls.create_admin.assert_awaited_once_with(
        calls.session, username="MyUser", password=" pass word "
    )


def test_create_admin_password_stdin_empty_line(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))

    cli.main(["create-admin", "--password-stdin", "MyUser"])

    # an empty password reaches create_admin, which refuses it with the length message
    calls.create_admin.assert_awaited_once_with(calls.session, username="MyUser", password="")


def test_create_admin_password_stdin_at_end(
    calls: Calls, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    assert cli.main(["create-admin", "--password-stdin", "MyUser"]) == 1

    calls.create_admin.assert_not_awaited()
    calls.create_engine.assert_not_called()
    assert capsys.readouterr().err == "No password on stdin.\n"


@pytest.mark.parametrize(
    ("error", "message"),
    [(EOFError, "No password entered.\n"), (KeyboardInterrupt, "\nCancelled.\n")],
)
@pytest.mark.parametrize("prompt", [0, 1], ids=["password", "confirm"])
def test_create_admin_prompt_interrupted(
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
    error: type[BaseException],
    message: str,
    prompt: int,
) -> None:
    calls.getpass.side_effect = [PASSWORD, error()] if prompt else [error()]

    assert cli.main(["create-admin", "MyUser"]) == 1

    calls.create_admin.assert_not_awaited()
    calls.create_engine.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == message


def test_create_admin_invalid(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    calls.create_admin.side_effect = AdminInvalid("Passwords must be at least 8 characters.")

    assert cli.main(["create-admin", "MyUser"]) == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "Passwords must be at least 8 characters.\n"


@pytest.mark.parametrize(
    ("command", "is_admin", "message"),
    [
        ("make-admin", True, "MyUser is now an admin.\n"),
        ("remove-admin", False, "MyUser is no longer an admin.\n"),
    ],
)
def test_set_admin(
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
    command: str,
    is_admin: bool,
    message: str,
) -> None:
    # the output uses the stored username, not the argument's case
    assert cli.main([command, "myuser"]) == 0

    calls.set_admin.assert_awaited_once_with(calls.session, username="myuser", is_admin=is_admin)
    assert capsys.readouterr().out == message


def test_set_admin_unknown_user(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    calls.set_admin.side_effect = UserNotFound("nobody")

    assert cli.main(["make-admin", "nobody"]) == 1

    assert capsys.readouterr().err == "No user named nobody.\n"


def test_reserve_username(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["reserve-username", "Endless_Moe"]) == 0

    calls.reserve_username.assert_awaited_once_with(calls.session, username="Endless_Moe")
    assert capsys.readouterr().out == "Reserved Endless_Moe.\n"


def test_reserve_username_invalid(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    calls.reserve_username.side_effect = ReservationInvalid(
        "The username MyUser belongs to an existing user."
    )

    assert cli.main(["reserve-username", "MyUser"]) == 1

    captured = capsys.readouterr()
    assert captured.err == "The username MyUser belongs to an existing user.\n"
    assert captured.out == ""


def test_purge_deleted(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["purge-deleted"]) == 0

    assert calls.purge_deleted_content.await_args is not None
    assert calls.purge_deleted_content.await_args.args == (calls.session,)
    now = calls.purge_deleted_content.await_args.kwargs["now"]
    assert now.tzinfo is UTC
    assert abs(datetime.now(UTC) - now) < timedelta(minutes=1)
    assert calls.purge_deleted_content.await_args.kwargs["retention"] == timedelta(days=30)
    assert capsys.readouterr().out == (
        "Purged posts: 2, comments: 5, post versions: 3, comment versions: 4.\n"
    )


def test_purge_audit_log(calls: Calls, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["purge-audit-log"]) == 0

    assert calls.purge_audit_log.await_args is not None
    assert calls.purge_audit_log.await_args.args == (calls.session,)
    kwargs = calls.purge_audit_log.await_args.kwargs
    assert kwargs["now"].tzinfo is UTC
    assert abs(datetime.now(UTC) - kwargs["now"]) < timedelta(minutes=1)
    assert kwargs["scrub_after"] == timedelta(days=90)
    assert kwargs["delete_after"] == timedelta(days=365)
    calls.purge_deleted_content.assert_not_awaited()
    assert capsys.readouterr().out == "Scrubbed audit events: 8, deleted: 3.\n"


def test_engine_from_settings(calls: Calls) -> None:
    cli.main(["make-admin", "MyUser"])

    calls.create_engine.assert_called_once_with(get_settings().database_url)
    calls.create_session_factory.assert_called_once_with(calls.engine)


@pytest.mark.parametrize("error", [None, UserNotFound("MyUser")])
def test_engine_disposed(calls: Calls, error: Exception | None) -> None:
    calls.set_admin.side_effect = error

    cli.main(["make-admin", "MyUser"])

    calls.engine.dispose.assert_awaited_once()


def test_no_command(calls: Calls) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main([])

    assert raised.value.code != 0
    calls.create_engine.assert_not_called()
