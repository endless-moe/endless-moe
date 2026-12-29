"""Markdown previews, both live ones and the ones shown when a submitted form has errors."""

from datetime import timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.groups import list_group_paths
from endless_moe.data.posts import normalize_text
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.post import TEXT_MAX_LENGTH, validate_text
from endless_moe.models.viewer import Viewer

# prefix for element ids in previews. posts, comments and messages use other prefixes so the ids
# can't clash with theirs on the same page
PREVIEW_ID_PREFIX = "preview"
PREVIEW_RATE_WINDOW = timedelta(minutes=1)


class PreviewInvalid(Exception):
    """`message` tells the user why the text can't be previewed."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class PreviewService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def preview_markdown(self, *, viewer: Viewer, text: str) -> str:
        """
        Render a live preview for a form.

        These are rate limited per user and invalid text counts toward the limit too.
        """
        limit_key = rate_limit_key("preview", str(viewer.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.preview_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        await count_attempt(self.redis, limit_key, window=PREVIEW_RATE_WINDOW)
        normalized = normalize_text(text)
        if normalized is not None:
            try:
                validate_text(normalized)
            except ValueError as error:
                raise PreviewInvalid(str(error)) from None
        return await self.form_preview(text)

    async def form_preview(self, text: str) -> str:
        """
        Render the preview for a form that is shown again after an error.

        Empty if the text is blank or too long, since a refused form can have text of any length.
        This isn't rate limited because it runs at most once per submit.
        """
        normalized = normalize_text(text)
        if normalized is None or len(normalized) > TEXT_MAX_LENGTH:
            return ""
        return render_markdown(normalized, PREVIEW_ID_PREFIX, await list_group_paths(self.session))
