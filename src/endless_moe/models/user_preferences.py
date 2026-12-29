from enum import StrEnum

from sqlalchemy import ForeignKey, String, true
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base
from endless_moe.models.listing import ListingPeriod, PostSort


class Theme(StrEnum):
    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"
    SOLARIZED_LIGHT = "solarized-light"
    SOLARIZED_DARK = "solarized-dark"
    GRUVBOX_LIGHT = "gruvbox-light"
    GRUVBOX_DARK = "gruvbox-dark"
    ALUCARD = "alucard"
    DRACULA = "dracula"


# in the theme control's option order
THEME_LABELS: dict[Theme, str] = {
    Theme.SYSTEM: "System",
    Theme.LIGHT: "Light",
    Theme.DARK: "Dark",
    Theme.SOLARIZED_LIGHT: "Solarized Light",
    Theme.SOLARIZED_DARK: "Solarized Dark",
    Theme.GRUVBOX_LIGHT: "Gruvbox Light",
    Theme.GRUVBOX_DARK: "Gruvbox Dark",
    Theme.ALUCARD: "Alucard",
    Theme.DRACULA: "Dracula",
}


class PageWidth(StrEnum):
    NARROW = "narrow"
    WIDE = "wide"
    FULL = "full"


# in the page width control's option order
PAGE_WIDTH_LABELS: dict[PageWidth, str] = {
    PageWidth.NARROW: "Narrow",
    PageWidth.WIDE: "Wide",
    PageWidth.FULL: "Full",
}


class UserPreferences(Base):
    """A user's account-wide view preferences. Users without a row have the defaults."""

    __tablename__ = "user_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    # a `Theme` value. no CHECK so adding one doesn't need a migration
    theme: Mapped[str] = mapped_column(String, server_default=Theme.SYSTEM.value)
    # a `PageWidth` value. no CHECK so adding one doesn't need a migration
    page_width: Mapped[str] = mapped_column(String, server_default=PageWidth.NARROW.value)
    collapse_old_comments: Mapped[bool] = mapped_column(server_default=true())
    # what home and groups without their own default open with. a `PostSort` and a `ListingPeriod`
    # value. no CHECK so adding one doesn't need a migration
    home_sort: Mapped[str] = mapped_column(String, server_default=PostSort.ACTIVITY.value)
    home_period: Mapped[str] = mapped_column(String, server_default=ListingPeriod.ALL.value)
