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
    """A mock and the child mocks and attribute names it was created with."""

    mock: MagicMock
    children: dict[str, Any]
    attributes: frozenset[str]


@cache
def _create(spec: type) -> _Reused:
    mock: MagicMock = create_autospec(spec, instance=True)
    return _Reused(mock, dict(mock._mock_children), frozenset(vars(mock)))


def reused_autospec(spec: type) -> MagicMock:
    """
    Return an autospecced mock instance of `spec`.

    Each class has one mock per run because creating them is slow. Every call resets it, so a test
    that calls this twice for the same class gets the same mock back without its configuration.
    Magic methods configured on the mock itself aren't reset.
    """
    reused = _create(spec)
    mock = reused.mock
    for name in mock.__dict__.keys() - reused.attributes:
        del mock.__dict__[name]
    mock._mock_children.clear()
    mock._mock_children.update(reused.children)
    for name, child in reused.children.items():
        # attributes that aren't methods are placeholders instead of mocks until they're used
        if isinstance(child, NonCallableMock):
            # a test may have moved the child to another parent with `attach_mock`. `reset_mock`
            # doesn't move it back
            mock.attach_mock(child, name)
    mock.reset_mock(return_value=True, side_effect=True)
    return mock


def patch_calls(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, *names: str
) -> SimpleNamespace:
    """
    Replace functions in a module with autospecced mocks. The result has each mock by name.

    The mocks aren't reused because `reset_mock` doesn't clear the `return_value` and `side_effect`
    of an autospecced function.
    """
    calls = SimpleNamespace()
    for name in names:
        mock = create_autospec(getattr(module, name))
        monkeypatch.setattr(module, name, mock)
        setattr(calls, name, mock)
    return calls


def unique_violation(constraint: str) -> IntegrityError:
    """Return the error SQLAlchemy raises when a row violates the unique index `constraint`."""
    # SQLAlchemy's asyncpg dialect puts the driver's exception at .orig.__cause__
    cause = UniqueViolationError("duplicate key value violates unique constraint")
    cause.constraint_name = constraint
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)
