from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base


class GroupListingDefault(Base):
    """
    The sort and period a group's page opens with for a user.

    Subgroups aren't affected. A group without a row uses the user's home default.
    """

    __tablename__ = "group_listing_defaults"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="RESTRICT"), primary_key=True
    )
    # a `PostSort` value. no CHECK so adding one doesn't need a migration
    sort: Mapped[str] = mapped_column(String)
    # a `ListingPeriod` value. no CHECK so adding one doesn't need a migration
    period: Mapped[str] = mapped_column(String)
