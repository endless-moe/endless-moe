from datetime import UTC, datetime

import pytest

from endless_moe.lib.cursors import TimeCursor


def test_time_cursor_round_trip() -> None:
    cursor = TimeCursor.parse("1734567890123456")

    assert cursor == TimeCursor(datetime(2024, 12, 19, 0, 24, 50, 123456, tzinfo=UTC))
    assert str(cursor) == "1734567890123456"


def test_time_cursor_epoch() -> None:
    assert str(TimeCursor(datetime(1970, 1, 1, tzinfo=UTC))) == "0"
    assert TimeCursor.parse("0") == TimeCursor(datetime(1970, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize(
    "value",
    [
        "abc12",
        "-1",
        "1734567890123456-abc12",
        "x12",
        "",
        "+12",
        "1.5",
        "١٢",
        # after year 9999, the last one datetime supports
        "999999999999999999",
        # too large for timedelta
        "9" * 20,
        # more digits than int() accepts
        "9" * 4301,
    ],
)
def test_time_cursor_parse_rejects(value: str) -> None:
    assert TimeCursor.parse(value) is None
