"""
Admin commands, run as `python -m endless_moe.cli`.

Ships in the app image and runs there, like migrations. Connects to `DATABASE_URL` directly;
no HTTP.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from getpass import getpass

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import get_settings
from endless_moe.data.users import UserNotFound
from endless_moe.db import create_engine, create_session_factory
from endless_moe.services.admins import (
    AdminInvalid,
    ReservationInvalid,
    create_admin,
    reserve_username,
    set_admin,
)
from endless_moe.services.purging import purge_audit_log, purge_deleted_content


class _CommandFailed(Exception):
    """A command refused; the message is printed to stderr."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m endless_moe.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create-admin", help="create a new admin account")
    create.add_argument("username")
    create.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from one line of stdin instead of prompting",
    )
    make = commands.add_parser("make-admin", help="make an existing user an admin")
    make.add_argument("username")
    remove = commands.add_parser("remove-admin", help="remove a user's admin role")
    remove.add_argument("username")
    reserve = commands.add_parser(
        "reserve-username", help="keep a username from ever being registered"
    )
    reserve.add_argument("username")
    commands.add_parser(
        "purge-deleted",
        help="erase deleted posts and comments, and earlier versions, past the retention window",
    )
    commands.add_parser(
        "purge-audit-log",
        help=(
            "blank IPs and user agents, and delete routine login events, past their retention "
            "windows"
        ),
    )
    return parser


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        line = sys.stdin.readline()
        # readline returns "" only at end of input; an empty line is "\n"
        if not line:
            raise _CommandFailed("No password on stdin.")
        # only the line ending; passwords may start or end with spaces
        return line.removesuffix("\n")
    try:
        password = getpass("Password: ")
        confirm = getpass("Confirm password: ")
    except EOFError:
        raise _CommandFailed("No password entered.") from None
    except KeyboardInterrupt:
        # getpass leaves the cursor on the prompt line
        raise _CommandFailed("\nCancelled.") from None
    if confirm != password:
        raise _CommandFailed("Passwords don't match.")
    return password


async def _with_session(operation: Callable[[AsyncSession], Awaitable[str]]) -> str:
    engine = create_engine(get_settings().database_url)
    try:
        async with create_session_factory(engine)() as session:
            return await operation(session)
    finally:
        await engine.dispose()


async def _create_admin(session: AsyncSession, *, username: str, password: str) -> str:
    user = await create_admin(session, username=username, password=password)
    return f"Created admin {user.username}."


async def _set_admin(session: AsyncSession, *, username: str, is_admin: bool) -> str:
    try:
        user = await set_admin(session, username=username, is_admin=is_admin)
    except UserNotFound as error:
        raise _CommandFailed(f"No user named {error.username}.") from error
    if is_admin:
        return f"{user.username} is now an admin."
    return f"{user.username} is no longer an admin."


async def _reserve_username(session: AsyncSession, *, username: str) -> str:
    await reserve_username(session, username=username)
    return f"Reserved {username}."


async def _purge_deleted(session: AsyncSession) -> str:
    counts = await purge_deleted_content(
        session, now=datetime.now(UTC), retention=get_settings().purge_retention
    )
    return (
        f"Purged posts: {counts.posts}, comments: {counts.comments}, "
        f"post versions: {counts.post_edits}, comment versions: {counts.comment_edits}."
    )


async def _purge_audit_log(session: AsyncSession) -> str:
    settings = get_settings()
    counts = await purge_audit_log(
        session,
        now=datetime.now(UTC),
        scrub_after=settings.audit_scrub_after,
        delete_after=settings.audit_delete_after,
    )
    return f"Scrubbed audit events: {counts.scrubbed}, deleted: {counts.deleted}."


def main(argv: list[str] | None = None) -> int:
    """Run the command `argv` names; return the exit status."""
    args = _parser().parse_args(argv)
    try:
        operation: Callable[[AsyncSession], Awaitable[str]]
        if args.command == "create-admin":
            password = _read_password(args.password_stdin)
            operation = partial(_create_admin, username=args.username, password=password)
        elif args.command == "reserve-username":
            operation = partial(_reserve_username, username=args.username)
        elif args.command == "purge-deleted":
            operation = _purge_deleted
        elif args.command == "purge-audit-log":
            operation = _purge_audit_log
        else:
            is_admin = args.command == "make-admin"
            operation = partial(_set_admin, username=args.username, is_admin=is_admin)
        message = asyncio.run(_with_session(operation))
    except (_CommandFailed, AdminInvalid, ReservationInvalid) as error:
        print(error, file=sys.stderr)
        return 1
    print(message)
    return 0


if __name__ == "__main__":  # pragma: no cover
    # runs only as a script
    sys.exit(main())
