"""
Pending recovery emails, stored as single-use tokens (`single_use_tokens`) for the confirm
link. Values hold the email's hash, never the address.

One per user; a new one replaces the one before. Expires `EMAIL_CONFIRMATION_TTL` after
creation.
"""

import json
from dataclasses import dataclass
from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.single_use_tokens import (
    TokenEntry,
    cancel_token,
    create_token,
    peek_token,
    take_token,
    token_pending,
)

EMAIL_CONFIRMATION_TTL = timedelta(hours=24)

# renaming invalidates every pending email
_KIND = "email-confirm"


@dataclass(frozen=True)
class PendingEmail:
    """A recovery email set by its owner, waiting for the confirm link to be clicked."""

    user_id: int
    email_hash: str
    note: str | None


def _pending(entry: TokenEntry | None) -> PendingEmail | None:
    if entry is None:
        return None
    try:
        return PendingEmail(entry.owner_id, **json.loads(entry.value))
    except ValueError, TypeError:
        return None


async def create_email_confirmation(redis: Redis, pending: PendingEmail) -> str:
    """Store `pending`, replacing the user's previous one, and return its token."""
    value = json.dumps({"email_hash": pending.email_hash, "note": pending.note})
    return await create_token(
        redis, _KIND, owner_id=pending.user_id, value=value, ttl=EMAIL_CONFIRMATION_TTL
    )


async def peek_email_confirmation(redis: Redis, token: str) -> PendingEmail | None:
    """
    Return the pending email `token` confirms, or `None` if it expired, was used or replaced,
    or is unreadable.
    """
    return _pending(await peek_token(redis, _KIND, token))


async def take_email_confirmation(redis: Redis, token: str) -> PendingEmail | None:
    """
    Return the pending email as `peek_email_confirmation` does, and delete it in the same
    step, so `token` works only once.
    """
    return _pending(await take_token(redis, _KIND, token))


async def email_confirmation_pending(redis: Redis, user_id: int) -> bool:
    """Return whether user `user_id` has a pending email."""
    return await token_pending(redis, _KIND, user_id)


async def cancel_email_confirmation(redis: Redis, user_id: int) -> None:
    """Delete user `user_id`'s pending email, if any."""
    await cancel_token(redis, _KIND, user_id)
