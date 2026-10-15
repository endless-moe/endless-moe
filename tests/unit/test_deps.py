from types import SimpleNamespace
from typing import Any, cast

from fastapi import Request

from endless_moe.deps import get_session


class FakeSession:
    closed = False

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        self.closed = True


async def test_get_session_yields_and_closes_session() -> None:
    session = FakeSession()
    app = SimpleNamespace(state=SimpleNamespace(session_factory=lambda: session))
    request = cast(Request, SimpleNamespace(app=app))

    dependency = get_session(request)
    yielded: object = await anext(dependency)
    assert yielded is session
    assert not session.closed

    await dependency.aclose()
    assert session.closed
