"""Listing positions written in URLs."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Self


class ItemKind(StrEnum):
    """The kind of item a listing tab shows, as written in its `type` query parameter."""

    POST = "post"
    COMMENT = "comment"


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class TimeCursor:
    """The time of an entry in a listing. Written in URLs as microseconds since the epoch."""

    at: datetime

    @classmethod
    def parse(cls, value: str) -> Self | None:
        """Parse a cursor from a URL. None if it's invalid."""
        # isdigit also accepts non-ASCII digits. int raises on more than 4300 digits and no datetime
        # needs more than 20
        if not (value.isascii() and value.isdigit() and len(value) <= 20):
            return None
        try:
            return cls(_EPOCH + timedelta(microseconds=int(value)))
        except OverflowError:
            return None

    def __str__(self) -> str:
        return str((self.at - _EPOCH) // timedelta(microseconds=1))
