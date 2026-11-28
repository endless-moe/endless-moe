"""
Markdown previews: the live preview the forms request while the writer types, and the preview a
refused form comes back with. The routes that re-render a refused form ask for the latter; the
services that refuse know nothing of previews.

Both render exactly as `render_markdown` stores text, under `PREVIEW_ID_PREFIX`. Live previews
are rate limited per user, `preview_user_limit` per `PREVIEW_RATE_WINDOW`.
"""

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

# element ids a preview generates start with this; no post or comment prefix does
PREVIEW_ID_PREFIX = "preview"
PREVIEW_RATE_WINDOW = timedelta(minutes=1)


class PreviewInvalid(Exception):
    """The text can't be previewed; `message` says why, for the writer."""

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
        Return Markdown `text` rendered by `render_markdown`, for a form's live preview.

        Every request counts toward `viewer`'s limit; at the limit, raises `RateLimited` without
        rendering. Raises `PreviewInvalid` for text `validate_text` rejects: too long, or with
        control characters.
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
        Return Markdown `text` rendered as a post or comment with that text would show it; `""` when
        blank or over `TEXT_MAX_LENGTH`, so a refused form of any length renders nothing large.

        Not rate limited: `preview_markdown` limits live previews, and refused forms render at
        most once per submit.
        """
        normalized = normalize_text(text)
        if normalized is None or len(normalized) > TEXT_MAX_LENGTH:
            return ""
        return render_markdown(normalized, PREVIEW_ID_PREFIX, await list_group_paths(self.session))
