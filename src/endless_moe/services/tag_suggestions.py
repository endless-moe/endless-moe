"""Suggestions for tag fields on posts and comments."""

from datetime import timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.posts import list_subtags_in_use
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.tag_list import list_listed_tags
from endless_moe.models.listed_tag import TagList
from endless_moe.models.tags import SERIES_TAG, TAG_MAX_LENGTH, tag_kind
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.tags import normalize_tags

SUGGESTION_LIMIT = 8
SUGGESTION_RATE_WINDOW = timedelta(minutes=1)


class TagSuggestService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def suggest(self, *, viewer: Viewer, q: str) -> list[str]:
        """
        Suggest whole tags for a partly typed one, from the sub-tags that visible posts use.

        Only parents that accept any sub-tag have suggestions. `spoiler` and `nsfw` get the titles
        used under `SERIES_TAG`. The tag list itself isn't searched because pages already have it.

        Every call counts toward a rate limit per user.
        """
        limit_key = rate_limit_key("tag_suggest", str(viewer.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.tag_suggest_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        await count_attempt(self.redis, limit_key, window=SUGGESTION_RATE_WINDOW)

        tag = next(iter(normalize_tags(q)), "")
        if "." not in tag or len(tag) > TAG_MAX_LENGTH:
            return []
        blocked: list[str] = []
        kind = tag_kind(tag)
        if kind is not None:
            prefix, parent = f"{kind}.", SERIES_TAG
        else:
            tag_list = TagList(await list_listed_tags(self.session))
            listed = tag_list.closest_parent(tag)
            may_add_any = viewer.may(Grant.EDIT_TAGS)
            if (
                listed is None
                or not listed.any_subtag
                or tag_list.blocked(listed.path, may_add_any=may_add_any) is not None
            ):
                return []
            prefix, parent = f"{listed.path}.", listed.path
            blocked = [
                other.path
                for other in tag_list.tags
                if other.path.startswith(prefix)
                and tag_list.blocked(other.path, may_add_any=may_add_any) is not None
            ]
        subtags = await list_subtags_in_use(
            self.session,
            parent=parent,
            text=tag.removeprefix(prefix),
            exclude=blocked,
            # "spoiler." is longer than "series.", so a long title may not fit after it
            max_length=TAG_MAX_LENGTH - len(prefix),
            limit=SUGGESTION_LIMIT,
        )
        return [f"{prefix}{subtag}" for subtag in subtags]
