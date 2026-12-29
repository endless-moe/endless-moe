from dataclasses import dataclass
from datetime import datetime

from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_grant import Grant
from endless_moe.models.user_preferences import PageWidth, Theme


@dataclass(frozen=True, slots=True)
class ViewerBan:
    """A ban that was active when the `Viewer` was built."""

    id: int
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class Preferences:
    """Account-wide view preferences. The defaults are for users without a `UserPreferences` row."""

    theme: Theme = Theme.SYSTEM
    page_width: PageWidth = PageWidth.NARROW
    collapse_old_comments: bool = True
    home_sort: PostSort = PostSort.ACTIVITY
    home_period: ListingPeriod = ListingPeriod.ALL

    @property
    def home_view(self) -> ListingView:
        """What home and groups without their own default open with."""
        return ListingView(self.home_sort, self.home_period)


@dataclass(frozen=True, slots=True)
class Viewer:
    """The logged-in user as of the start of the request. `grants` are the site-wide ones."""

    id: int
    username: str
    is_admin: bool
    grants: frozenset[str]
    ban: ViewerBan | None
    preferences: Preferences = Preferences()

    @property
    def banned(self) -> bool:
        return self.ban is not None

    def may(self, grant: Grant) -> bool:
        """Check for a grant. Admins have all of them. Banned users have none, even admins."""
        if self.banned:
            return False
        return self.is_admin or Grant.ALL in self.grants or grant in self.grants
