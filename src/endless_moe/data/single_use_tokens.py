"""
Single-use tokens in Valkey for links sent to a user, keyed by the token's digest.

Each kind keeps at most one live token per owner: `<kind>-user:<owner_id>` holds the digest of
the latest, so a new one replaces the one before. Both keys expire `ttl` after creation.
Token keys are `<kind>:<digest>`; their values hold the owner id and the caller's value.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from redis.asyncio import Redis

from endless_moe.lib.tokens import new_token, token_digest


@dataclass(frozen=True)
class TokenEntry:
    """What a token stands for: its owner and the value stored with it."""

    owner_id: int
    value: str


def _token_key(kind: str, digest: str) -> str:
    return f"{kind}:{digest}"


def _owner_key(kind: str, owner_id: int) -> str:
    return f"{kind}-user:{owner_id}"


def _entry(stored: bytes | str | None) -> TokenEntry | None:
    if stored is None:
        return None
    # the client returns bytes, as main.py doesn't set decode_responses
    try:
        owner_id, separator, value = cast(bytes, stored).decode().partition(":")
        if not separator:
            return None
        return TokenEntry(int(owner_id), value)
    except ValueError:
        return None


async def create_token(
    redis: Redis, kind: str, *, owner_id: int, value: str, ttl: timedelta
) -> str:
    """Store `value` for `owner_id`, replacing their previous `kind` token; return the token."""
    token = new_token()
    digest = token_digest(token)
    await redis.set(_token_key(kind, digest), f"{owner_id}:{value}", ex=ttl)
    # swaps and returns the old digest in one step, so each replaced token is deleted by
    # exactly one caller even when requests overlap
    previous = await redis.set(_owner_key(kind, owner_id), digest, ex=ttl, get=True)
    if previous is not None:
        await redis.delete(_token_key(kind, cast(bytes, previous).decode()))
    return token


async def peek_token(redis: Redis, kind: str, token: str) -> TokenEntry | None:
    """
    Return what `token` stands for, or `None` if it expired, was used or replaced, or is
    unreadable.
    """
    return _entry(await redis.get(_token_key(kind, token_digest(token))))


async def take_token(redis: Redis, kind: str, token: str) -> TokenEntry | None:
    """
    Return what `token` stands for as `peek_token` does, and delete it in the same step, so
    `token` works only once.

    Deletes the owner's pointer only if it still names this token, so a newer one stays
    cancellable.
    """
    digest = token_digest(token)
    entry = _entry(await redis.getdel(_token_key(kind, digest)))
    if entry is not None:
        # DELIFEQ (Valkey 9.0+) compares and deletes in one step
        await redis.execute_command(  # type: ignore[no-untyped-call]
            "DELIFEQ", _owner_key(kind, entry.owner_id), digest
        )
    return entry


async def token_pending(redis: Redis, kind: str, owner_id: int) -> bool:
    """Return whether `owner_id` has a live `kind` token."""
    return bool(await redis.exists(_owner_key(kind, owner_id)))


async def cancel_token(redis: Redis, kind: str, owner_id: int) -> None:
    """Delete `owner_id`'s live `kind` token, if any."""
    previous = await redis.getdel(_owner_key(kind, owner_id))
    if previous is not None:
        await redis.delete(_token_key(kind, cast(bytes, previous).decode()))
