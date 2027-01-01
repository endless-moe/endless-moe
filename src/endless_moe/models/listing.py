"""How a post listing is sorted, how far back it goes and what it's filtered by."""

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum


class PostSort(StrEnum):
    ACTIVITY = "activity"
    NEW = "new"
    OLD = "old"
    COMMENTS = "comments"
    VOTES = "votes"


class ListingPeriod(StrEnum):
    DAY = "24h"
    THREE_DAYS = "3d"
    WEEK = "7d"
    ALL = "all"

    @property
    def window(self) -> timedelta | None:
        """How far back posts are listed. None if there's no limit."""
        return _PERIOD_WINDOWS[self]


_PERIOD_WINDOWS = {
    ListingPeriod.DAY: timedelta(days=1),
    ListingPeriod.THREE_DAYS: timedelta(days=3),
    ListingPeriod.WEEK: timedelta(days=7),
    ListingPeriod.ALL: None,
}


@dataclass(frozen=True, slots=True)
class ListingView:
    """The defaults apply when no view is saved or requested."""

    sort: PostSort = PostSort.ACTIVITY
    period: ListingPeriod = ListingPeriod.ALL


class FilterKind(StrEnum):
    """What a listing is filtered by. The values are also the keys in the URL."""

    TAG = "tag"
    DOMAIN = "domain"


@dataclass(frozen=True, slots=True)
class ListingFilter:
    """
    Limits a listing to a tag with its sub-tags or a link domain with its subdomains.

    `value` has to come from `services.tags.parse_tag` or `models.post.validate_domain`.
    """

    kind: FilterKind
    value: str
