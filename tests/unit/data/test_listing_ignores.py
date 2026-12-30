from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from endless_moe.data.listing_ignores import (
    add_listing_ignore,
    count_listing_ignores,
    delete_listing_ignore,
    delete_user_listing_ignores,
    has_listing_ignore,
    list_listing_ignores,
    listing_ignores_apply,
)
from endless_moe.models.listing import FilterKind, ListingFilter
from tests.unit.data.statements import executed, params, result_rows, sql

AT = datetime(2026, 12, 29, 12, tzinfo=UTC)
ASK = ListingFilter(FilterKind.TAG, "ask")
EXAMPLE = ListingFilter(FilterKind.DOMAIN, "example.com")
# the condition for user 7's ignores with the same path
SAME_PATH = [
    (
        ASK,
        "listing_ignores.user_id = 7 AND listing_ignores.kind = 'tag' "
        "AND tag_path(listing_ignores.value) = tag_path('ask')",
    ),
    (
        EXAMPLE,
        "listing_ignores.user_id = 7 AND listing_ignores.kind = 'domain' "
        "AND domain_path(listing_ignores.value) = domain_path('example.com')",
    ),
]


async def test_add_listing_ignore(session: MagicMock) -> None:
    await add_listing_ignore(session, user_id=7, ignored=ASK, at=AT)

    statement = executed(session)
    assert sql(statement) == (
        "INSERT INTO listing_ignores (user_id, kind, value, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(kind)s::VARCHAR, %(value)s::VARCHAR, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, kind, value) DO NOTHING"
    )
    assert params(statement) == {"user_id": 7, "kind": "tag", "value": "ask", "created_at": AT}
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(("ignored", "condition"), SAME_PATH, ids=["tag", "domain"])
async def test_delete_listing_ignore(
    session: MagicMock, ignored: ListingFilter, condition: str
) -> None:
    await delete_listing_ignore(session, user_id=7, ignored=ignored)

    assert sql(executed(session), literal_binds=True) == (
        f"DELETE FROM listing_ignores WHERE {condition}"
    )
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize(("ignored", "condition"), SAME_PATH, ids=["tag", "domain"])
async def test_has_listing_ignore(
    session: MagicMock, ignored: ListingFilter, condition: str, found: bool
) -> None:
    session.scalar.return_value = found

    assert await has_listing_ignore(session, user_id=7, ignored=ignored) is found

    assert sql(session.scalar.await_args.args[0], literal_binds=True) == (
        f"SELECT EXISTS (SELECT * FROM listing_ignores WHERE {condition}) AS anon_1"
    )


async def test_count_listing_ignores(session: MagicMock) -> None:
    session.scalar.return_value = 3

    assert await count_listing_ignores(session, user_id=7) == 3

    assert sql(session.scalar.await_args.args[0], literal_binds=True) == (
        "SELECT count(*) AS count_1 FROM listing_ignores WHERE listing_ignores.user_id = 7"
    )


async def test_list_listing_ignores(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("domain", "example.com"), ("tag", "ask"))

    ignored = await list_listing_ignores(session, user_id=7)

    assert ignored == [EXAMPLE, ASK]
    assert all(isinstance(item.kind, FilterKind) for item in ignored)
    assert sql(executed(session), literal_binds=True) == (
        "SELECT listing_ignores.kind, listing_ignores.value FROM listing_ignores "
        "WHERE listing_ignores.user_id = 7 "
        "ORDER BY listing_ignores.created_at DESC, listing_ignores.value"
    )


async def test_delete_user_listing_ignores(session: MagicMock) -> None:
    await delete_user_listing_ignores(session, user_id=7)

    session.execute.assert_awaited_once()
    assert sql(executed(session), literal_binds=True) == (
        "DELETE FROM listing_ignores WHERE listing_ignores.user_id = 7"
    )
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("found", [True, False])
@pytest.mark.parametrize(
    ("viewed", "skipped_tags", "skipped_domains"),
    [
        (None, "", ""),
        (ASK, " AND NOT (tag_path('ask') <@ tag_path(listing_ignores.value))", ""),
        (
            EXAMPLE,
            "",
            " AND NOT (domain_path('example.com') <@ domain_path(listing_ignores.value))",
        ),
    ],
)
async def test_listing_ignores_apply(
    session: MagicMock,
    viewed: ListingFilter | None,
    skipped_tags: str,
    skipped_domains: str,
    found: bool,
) -> None:
    session.scalar.return_value = found

    assert await listing_ignores_apply(session, user_id=7, viewed=viewed) is found

    compiled = sql(session.scalar.await_args.args[0], literal_binds=True)
    assert (
        "(EXISTS (SELECT tag_path(listing_ignores.value) AS tag_path_1 FROM listing_ignores"
        f" WHERE listing_ignores.user_id = 7 AND listing_ignores.kind = 'tag'{skipped_tags}))"
        " OR (EXISTS (SELECT domain_path(listing_ignores.value) AS domain_path_1"
        " FROM listing_ignores WHERE listing_ignores.user_id = 7"
        f" AND listing_ignores.kind = 'domain'{skipped_domains}))"
    ) in compiled
