from datetime import UTC, datetime, timedelta, timezone

import pytest

from endless_moe.lib.time import describe_age

NOW = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("age", "description"),
    [
        (timedelta(seconds=-5), "just now"),
        (timedelta(0), "just now"),
        (timedelta(seconds=59), "just now"),
        (timedelta(seconds=60), "1 minute ago"),
        (timedelta(seconds=119), "1 minute ago"),
        (timedelta(minutes=2), "2 minutes ago"),
        (timedelta(minutes=59, seconds=59), "59 minutes ago"),
        (timedelta(hours=1), "1 hour ago"),
        (timedelta(hours=23, minutes=59), "23 hours ago"),
        (timedelta(days=1), "1 day ago"),
        (timedelta(days=29, hours=23), "29 days ago"),
        (timedelta(days=30), "2026-09-19"),
    ],
)
def test_describe_age(age: timedelta, description: str) -> None:
    assert describe_age(NOW - age, NOW) == description


def test_old_date_shown_in_utc() -> None:
    # 23:00 at UTC-5 is 04:00 the next day in UTC
    then = datetime(2026, 1, 1, 23, 0, tzinfo=timezone(timedelta(hours=-5)))

    assert describe_age(then, NOW) == "2026-01-02"
