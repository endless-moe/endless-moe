"""Rendering of the statements that data functions pass to the session, and results for them."""

from typing import Any
from unittest.mock import MagicMock, create_autospec

from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Result

_DIALECT = postgresql.dialect()  # type: ignore[no-untyped-call]


def sql(statement: Any, *, literal_binds: bool = False) -> str:
    """
    Return `statement` as PostgreSQL, with each run of whitespace collapsed to one space.

    `literal_binds` writes the bound values into the SQL instead of placeholders.
    """
    compiled = statement.compile(
        dialect=_DIALECT, compile_kwargs={"literal_binds": True} if literal_binds else {}
    )
    return " ".join(str(compiled).split())


def params(statement: Any) -> dict[str, Any]:
    """Return the values bound in `statement`, by placeholder name."""
    values: dict[str, Any] = statement.compile(dialect=_DIALECT).params
    return values


def executed(session: MagicMock, index: int = -1) -> Any:
    """Return the statement of the `index`th `session.execute` call, by default the last."""
    return session.execute.await_args_list[index].args[0]


def result_rows(*rows: Any) -> MagicMock:
    """Return an autospecced `Result` whose `all()` returns `rows`."""
    result: MagicMock = create_autospec(Result, instance=True)
    result.all.return_value = list(rows)
    return result
