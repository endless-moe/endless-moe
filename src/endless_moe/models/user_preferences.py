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
    """A user's account-wide view preferences, one column each; no row means every default."""

    __tablename__ = "user_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    # a `Theme` value; no check constraint, so adding a theme only needs an enum update
    theme: Mapped[str] = mapped_column(String, server_default=Theme.SYSTEM.value)
    # a `PageWidth` value; no check constraint, so adding a width only needs an enum update
    page_width: Mapped[str] = mapped_column(String, server_default=PageWidth.NARROW.value)
    collapse_old_comments: Mapped[bool] = mapped_column(server_default=true())
    # a `PostSort` and a `ListingPeriod` value, what home opens with, and groups without their
    # own default; no check constraints, so adding a value only needs an enum update
    home_sort: Mapped[str] = mapped_column(String, server_default=PostSort.ACTIVITY.value)
    home_period: Mapped[str] = mapped_column(String, server_default=ListingPeriod.ALL.value)
