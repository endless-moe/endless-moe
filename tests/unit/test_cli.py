import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from endless_moe import cli
from endless_moe.config import get_settings
from endless_moe.data.users import UserNotFound
from endless_moe.data.votes import ClosedVoting
from endless_moe.services.admins import AdminInvalid, ReservationInvalid
from endless_moe.services.purging import AuditPurgeCounts, PurgeCounts
from tests.unit.builders import make_user
from tests.unit.mocks import patch_calls, reused_autospec

PASSWORD = "mai waifu"


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, session: MagicMock) -> SimpleNamespace:
    """Return mocks of the functions `cli` calls, plus the `engine` and `session` it gets."""
    calls = patch_calls(
        monkeypatch,
        cli,
        "create_admin",
        "set_admin",
        "reserve_username",
        "purge_deleted_content",
        "purge_audit_log",
        "purge_post_visits",
        "close_voting",
        "create_engine",
        "create_session_factory",
        "getpass",
        "get_email_hash",
        "email_set_old_hashes",
        "verify_secret",
    )
    calls.engine = reused_autospec(AsyncEngine)
    calls.session = session
    # the app only uses this as `async with factory() as session`
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    calls.create_engine.return_value = calls.engine
    calls.create_session_factory.return_value = factory
    calls.create_admin.return_value = make_user(id=7, username="MyUser", is_admin=True)
    calls.set_admin.return_value = make_user(id=7, username="MyUser")
    calls.getpass.return_value = PASSWORD
    calls.purge_deleted_content.return_value = PurgeCounts(
        posts=2,
        comments=5,
        post_edits=3,
        comment_edits=4,
        post_log_entries=6,
        mod_notes=7,
        messages=9,
        conversation_subjects=1,
        report_texts=8,
    )
    calls.purge_audit_log.return_value = AuditPurgeCounts(scrubbed=8, deleted=3, email_hashes=2)
    calls.purge_post_visits.return_value = 4
    calls.close_voting.return_value = ClosedVoting(posts=2, comments=3, votes=40)
    calls.get_email_hash.return_value = (7, "$argon2id$current")
    calls.email_set_old_hashes.return_value = []
    calls.verify_secret.return_value = False
    return calls


def test_create_admin_prompts_twice(
    calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create-admin", "MyUser"]) == 0

    assert [c.args for c in calls.getpass.call_args_list] == [
        ("Password: ",),
        ("Confirm password: ",),
    ]
    calls.create_admin.assert_awaited_once_with(calls.session, username="MyUser", password=PASSWORD)
    assert capsys.readouterr().out == "Created admin MyUser.\n"


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ([PASSWORD, "something else"], "Passwords don't match.\n"),
        ([EOFError], "No password entered.\n"),
        ([PASSWORD, EOFError], "No password entered.\n"),
        ([KeyboardInterrupt], "\nCancelled.\n"),
        ([PASSWORD, KeyboardInterrupt], "\nCancelled.\n"),
    ],
    ids=["mismatch", "password_eof", "confirm_eof", "password_cancelled", "confirm_cancelled"],
)
def test_create_admin_prompt_refused(
    calls: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    answers: list[str | type[BaseException]],
    message: str,
) -> None:
    calls.getpass.side_effect = answers

    assert cli.main(["create-admin", "MyUser"]) == 1

    calls.create_admin.assert_not_awaited()
    calls.create_engine.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == message


@pytest.mark.parametrize(
    ("stdin", "password"),
    [
        ("pass word here\n", "pass word here"),
        (" pass word \n", " pass word "),
        # create_admin refuses this one for its length
        ("\n", ""),
    ],
    ids=["plain", "outer_spaces", "empty_line"],
)
def test_create_admin_password_stdin(
    calls: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, stdin: str, password: str
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))

    assert cli.main(["create-admin", "--password-stdin", "MyUser"]) == 0

    calls.getpass.assert_not_called()
    calls.create_admin.assert_awaited_once_with(calls.session, username="MyUser", password=password)


def test_create_admin_password_stdin_at_end(
    calls: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    assert cli.main(["create-admin", "--password-stdin", "MyUser"]) == 1

    calls.create_admin.assert_not_awaited()
    calls.create_engine.assert_not_called()
    assert capsys.readouterr().err == "No password on stdin.\n"


def test_create_admin_invalid(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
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
    calls: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    command: str,
    is_admin: bool,
    message: str,
) -> None:
    # the output has the stored username, which can differ in case
    assert cli.main([command, "myuser"]) == 0

    calls.set_admin.assert_awaited_once_with(calls.session, username="myuser", is_admin=is_admin)
    assert capsys.readouterr().out == message


def test_set_admin_unknown_user(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    calls.set_admin.side_effect = UserNotFound("nobody")

    assert cli.main(["make-admin", "nobody"]) == 1

    assert capsys.readouterr().err == "No user named nobody.\n"


def test_reserve_username(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["reserve-username", "Endless_Moe"]) == 0

    calls.reserve_username.assert_awaited_once_with(calls.session, username="Endless_Moe")
    assert capsys.readouterr().out == "Reserved Endless_Moe.\n"


def test_reserve_username_invalid(
    calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.reserve_username.side_effect = ReservationInvalid(
        "The username MyUser belongs to an existing user."
    )

    assert cli.main(["reserve-username", "MyUser"]) == 1

    captured = capsys.readouterr()
    assert captured.err == "The username MyUser belongs to an existing user.\n"
    assert captured.out == ""


def test_purge_deleted(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["purge-deleted"]) == 0

    assert calls.purge_deleted_content.await_args is not None
    assert calls.purge_deleted_content.await_args.args == (calls.session,)
    now = calls.purge_deleted_content.await_args.kwargs["now"]
    assert now.tzinfo is UTC
    assert abs(datetime.now(UTC) - now) < timedelta(minutes=1)
    assert calls.purge_deleted_content.await_args.kwargs["retention"] == timedelta(days=30)
    assert capsys.readouterr().out == (
        "Purged posts: 2, comments: 5, post versions: 3, comment versions: 4, "
        "post log entries: 6, mod notes: 7, messages: 9, message subjects: 1, report texts: 8.\n"
    )


def test_purge_audit_log(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["purge-audit-log"]) == 0

    assert calls.purge_audit_log.await_args is not None
    assert calls.purge_audit_log.await_args.args == (calls.session,)
    kwargs = calls.purge_audit_log.await_args.kwargs
    assert kwargs["now"].tzinfo is UTC
    assert abs(datetime.now(UTC) - kwargs["now"]) < timedelta(minutes=1)
    assert kwargs["scrub_after"] == timedelta(days=90)
    assert kwargs["delete_after"] == timedelta(days=365)
    calls.purge_deleted_content.assert_not_awaited()
    assert capsys.readouterr().out == (
        "Scrubbed audit events: 8, deleted: 3, email hashes removed: 2.\n"
    )


def test_purge_post_visits(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["purge-post-visits"]) == 0

    assert calls.purge_post_visits.await_args is not None
    assert calls.purge_post_visits.await_args.args == (calls.session,)
    kwargs = calls.purge_post_visits.await_args.kwargs
    assert kwargs["now"].tzinfo is UTC
    assert abs(datetime.now(UTC) - kwargs["now"]) < timedelta(minutes=1)
    assert kwargs["retention"] == timedelta(days=90)
    calls.purge_deleted_content.assert_not_awaited()
    calls.purge_audit_log.assert_not_awaited()
    assert capsys.readouterr().out == "Deleted post visits: 4.\n"


def test_close_voting(calls: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["close-voting"]) == 0

    assert calls.close_voting.await_args is not None
    assert calls.close_voting.await_args.args == (calls.session,)
    kwargs = calls.close_voting.await_args.kwargs
    assert kwargs["now"].tzinfo is UTC
    assert abs(datetime.now(UTC) - kwargs["now"]) < timedelta(minutes=1)
    assert kwargs["period"] == timedelta(days=30)
    assert capsys.readouterr().out == (
        "Closed voting on posts: 2, comments: 3. Deleted votes: 40.\n"
    )


EMAIL = "Me@Example.com"
OLD_NEWER = datetime(2026, 11, 5, 12, tzinfo=UTC)
OLD_OLDER = datetime(2026, 10, 1, 12, tzinfo=UTC)


def _check_email(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stdin: str
) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    status = cli.main(["check-email", "MyUser"])
    output = capsys.readouterr()
    for text in (output.out, output.err):
        assert EMAIL.lower() not in text.lower()
        assert "$argon2" not in text
    return status, output.out, output.err


def test_check_email_current_match(
    calls: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.verify_secret.return_value = True

    status, out, _ = _check_email(monkeypatch, capsys, f"  {EMAIL} \n")

    assert status == 0
    assert out == "current: match\n"
    calls.get_email_hash.assert_awaited_once_with(calls.session, "MyUser")
    calls.email_set_old_hashes.assert_awaited_once_with(calls.session, 7)
    calls.verify_secret.assert_awaited_once_with(
        secret="me@example.com", hashed="$argon2id$current"
    )


def test_check_email_old_match(
    calls: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.email_set_old_hashes.return_value = [
        (OLD_NEWER, "$argon2id$newer"),
        (OLD_OLDER, "$argon2id$older"),
    ]
    calls.verify_secret.side_effect = [False, False, True]

    status, out, _ = _check_email(monkeypatch, capsys, f"{EMAIL}\n")

    assert status == 0
    assert out == ("current: no match\nold (2026-11-05): no match\nold (2026-10-01): match\n")
    assert [c.kwargs["hashed"] for c in calls.verify_secret.await_args_list] == [
        "$argon2id$current",
        "$argon2id$newer",
        "$argon2id$older",
    ]


def test_check_email_none(
    calls: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.get_email_hash.return_value = (7, None)

    status, out, _ = _check_email(monkeypatch, capsys, f"{EMAIL}\n")

    assert status == 0
    assert out == "current: none\n"
    calls.verify_secret.assert_not_awaited()


def test_check_email_unknown_user(
    calls: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.get_email_hash.return_value = None

    status, out, err = _check_email(monkeypatch, capsys, f"{EMAIL}\n")

    assert status == 1
    assert out == ""
    assert err == "No user named MyUser.\n"
    calls.email_set_old_hashes.assert_not_awaited()
    calls.verify_secret.assert_not_awaited()


@pytest.mark.parametrize("stdin", ["", "\n", "   \n"])
def test_check_email_no_email(
    calls: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdin: str,
) -> None:
    status, _, err = _check_email(monkeypatch, capsys, stdin)

    assert status == 1
    assert err == "No email on stdin.\n"
    calls.create_engine.assert_not_called()


@pytest.mark.parametrize("error", [None, UserNotFound("MyUser")])
def test_engine(calls: SimpleNamespace, error: Exception | None) -> None:
    calls.set_admin.side_effect = error

    cli.main(["make-admin", "MyUser"])

    calls.create_engine.assert_called_once_with(get_settings().database_url)
    calls.create_session_factory.assert_called_once_with(calls.engine)
    calls.engine.dispose.assert_awaited_once()


def test_no_command(calls: SimpleNamespace) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main([])

    assert raised.value.code != 0
    calls.create_engine.assert_not_called()
