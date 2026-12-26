"""How a post listing is sorted and how far back it goes."""

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum


class PostSort(StrEnum):
    ACTIVITY = "activity"
    NEW = "new"
    OLD = "old"
    COMMENTS = "comments"


class ListingPeriod(StrEnum):
    DAY = "24h"
    THREE_DAYS = "3d"
    WEEK = "7d"
    ALL = "all"

    @property
    def window(self) -> timedelta | None:
        """How far back posts are listed; `None` for no limit."""
        return _PERIOD_WINDOWS[self]


_PERIOD_WINDOWS = {
    ListingPeriod.DAY: timedelta(days=1),
    ListingPeriod.THREE_DAYS: timedelta(days=3),
    ListingPeriod.WEEK: timedelta(days=7),
    ListingPeriod.ALL: None,
}


@dataclass(frozen=True, slots=True)
class ListingView:
    """A listing's sort and period; the defaults apply when no view is saved or requested."""

    sort: PostSort = PostSort.ACTIVITY
    period: ListingPeriod = ListingPeriod.ALL
