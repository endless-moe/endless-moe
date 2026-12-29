from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base, IdMixin


class PostEdit(IdMixin, Base):
    """
    A post's text and tags from before an edit. Only admins can see these.

    Edits in the grace period aren't saved.
    """

    __tablename__ = "post_edits"

    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"), index=True)
    # when this version was replaced
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Markdown source. NULL if the post had no text
    text: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), server_default=sql_text("'{}'"))
