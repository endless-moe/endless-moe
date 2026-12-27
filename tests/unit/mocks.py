from dataclasses import dataclass
from functools import cache
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, NonCallableMock, create_autospec

import pytest

# asyncpg doesn't include py.typed
from asyncpg.exceptions import UniqueViolationError  # type: ignore[import-untyped]
from sqlalchemy.exc import IntegrityError


@dataclass(frozen=True)
class _Reused:
    """A mock with the child mocks and attribute names it was created with."""

    mock: MagicMock
    children: dict[str, Any]
    attributes: frozenset[str]


@cache
def _create(spec: type) -> _Reused:
    mock: MagicMock = create_autospec(spec, instance=True)
    return _Reused(mock, dict(mock._mock_children), frozenset(vars(mock)))


def reused_autospec(spec: type) -> MagicMock:
    """
    Return the autospecced mock instance of `spec`, created once per run and reset on each call.

    A test asking twice for one class gets the same object, and the second call resets it.
    Magic methods configured on the mock itself aren't reset.
    """
    reused = _create(spec)
    mock = reused.mock
    for name in mock.__dict__.keys() - reused.attributes:
        del mock.__dict__[name]
    mock._mock_children.clear()
    mock._mock_children.update(reused.children)
    for name, child in reused.children.items():
        # non-method attributes are placeholders until first use, not mocks
        if isinstance(child, NonCallableMock):
            # `attach_mock` in a test moves a child to another parent; `reset_mock` leaves it there
            mock.attach_mock(child, name)
    mock.reset_mock(return_value=True, side_effect=True)
    return mock


def patch_calls(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, *names: str
) -> SimpleNamespace:
    """
    Replace the functions `names` in `module` with autospecced mocks, returned by name.

    The mocks are new each time: `reset_mock` on an autospecced function leaves its
    `return_value` and `side_effect` in place.
    """
    calls = SimpleNamespace()
    for name in names:
        mock = create_autospec(getattr(module, name))
        monkeypatch.setattr(module, name, mock)
        setattr(calls, name, mock)
    return calls


def unique_violation(constraint: str) -> IntegrityError:
    """Return the error SQLAlchemy raises when a row violates the unique index `constraint`."""
    # matches the asyncpg dialect: driver exception at .orig.__cause__, not .orig
    cause = UniqueViolationError("duplicate key value violates unique constraint")
    cause.constraint_name = constraint
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)
