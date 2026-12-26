from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base


class GroupListingDefault(Base):
    """
    The sort and period a group's page opens with for a user; one row per user and group. Covers
    that exact group, not its subgroups. Without a row, the group follows the user's home default.
    """

    __tablename__ = "group_listing_defaults"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="RESTRICT"), primary_key=True
    )
    # a `PostSort` value; no check constraint, so adding a sort only needs an enum update
    sort: Mapped[str] = mapped_column(String)
    # a `ListingPeriod` value; no check constraint, so adding a period only needs an enum update
    period: Mapped[str] = mapped_column(String)
