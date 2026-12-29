"""
Recovery emails waiting for their confirm link to be used, stored as single-use tokens.

Only the email's hash is stored and never the address. Each user has at most one pending email. A
new one replaces it.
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
    """Store a pending email, replacing the user's previous one, and return its token."""
    value = json.dumps({"email_hash": pending.email_hash, "note": pending.note})
    return await create_token(
        redis, _KIND, owner_id=pending.user_id, value=value, ttl=EMAIL_CONFIRMATION_TTL
    )


async def peek_email_confirmation(redis: Redis, token: str) -> PendingEmail | None:
    """
    Get the pending email for a token without using the token up.

    None if it expired, was used or replaced, or its stored value is malformed.
    """
    return _pending(await peek_token(redis, _KIND, token))


async def take_email_confirmation(redis: Redis, token: str) -> PendingEmail | None:
    """
    Use up a token and return its pending email.

    Only one of two requests at the same time gets it. None if it expired, was used or replaced, or
    its stored value is malformed.
    """
    return _pending(await take_token(redis, _KIND, token))


async def email_confirmation_pending(redis: Redis, user_id: int) -> bool:
    return await token_pending(redis, _KIND, user_id)


async def cancel_email_confirmation(redis: Redis, user_id: int) -> None:
    await cancel_token(redis, _KIND, user_id)
