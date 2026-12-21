"""Listing positions written in URLs."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Self


class ItemKind(StrEnum):
    """Which kind of item a single-kind listing tab shows, as written in its `type` query."""

    POST = "post"
    COMMENT = "comment"


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class TimeCursor:
    """
    A position on a time-ordered listing: an entry's time. Written in URLs as microseconds since
    the epoch.
    """

    at: datetime

    @classmethod
    def parse(cls, value: str) -> Self | None:
        """Return the cursor `str` wrote as `value`; `None` for a value `str` never writes."""
        # isdigit alone accepts non-ASCII digits, which int() also reads; int() refuses over
        # 4300 digits, and 20 is past any datetime
        if not (value.isascii() and value.isdigit() and len(value) <= 20):
            return None
        try:
            return cls(_EPOCH + timedelta(microseconds=int(value)))
        except OverflowError:
            return None

    def __str__(self) -> str:
        return str((self.at - _EPOCH) // timedelta(microseconds=1))
