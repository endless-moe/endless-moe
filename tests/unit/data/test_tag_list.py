from unittest.mock import MagicMock

import pytest

from endless_moe.data import tag_list
from endless_moe.data.tag_list import create_listed_tag, get_listed_tag, list_listed_tags
from endless_moe.models import ListedTag
from tests.unit.builders import make_listed_tag
from tests.unit.data.statements import params, sql
from tests.unit.mocks import patch_calls


async def test_list_listed_tags(session: MagicMock) -> None:
    rows = [make_listed_tag(id=1), make_listed_tag(id=2)]
    session.scalars.return_value = rows

    assert await list_listed_tags(session) == rows

    assert sql(session.scalars.await_args.args[0]).endswith("FROM listed_tags")


@pytest.mark.parametrize("lock", [False, True])
async def test_get_listed_tag(session: MagicMock, lock: bool) -> None:
    found = make_listed_tag(slug="ab12")
    session.scalar.return_value = found

    assert await get_listed_tag(session, "AB12", lock=lock) is found

    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE listed_tags.slug = %(slug_1)s::VARCHAR" in compiled
    assert "retired_at IS" not in compiled
    assert params(statement) == {"slug_1": "ab12"}
    assert compiled.endswith("FOR UPDATE") is lock
    assert statement.get_execution_options().get("populate_existing", False) is lock


@pytest.mark.parametrize("slug", ["", "o0", "ab\x00c"])
async def test_get_listed_tag_not_slug(session: MagicMock, slug: str) -> None:
    assert await get_listed_tag(session, slug) is None
    session.scalar.assert_not_awaited()


async def test_create_listed_tag(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    insert_with_slug = patch_calls(monkeypatch, tag_list, "insert_with_slug").insert_with_slug
    insert_with_slug.return_value = make_listed_tag()

    tag = await create_listed_tag(
        session, path="ask", description="A question", hue=240, any_subtag=False, mod_only=True
    )

    assert tag is insert_with_slug.return_value
    insert_with_slug.assert_awaited_once_with(
        session,
        ListedTag,
        path="ask",
        description="A question",
        hue=240,
        any_subtag=False,
        mod_only=True,
    )
    session.commit.assert_not_awaited()
