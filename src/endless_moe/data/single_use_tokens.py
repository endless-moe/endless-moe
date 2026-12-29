"""
Single-use tokens in Valkey for links sent to a user.

`<kind>:<digest>` holds the owner's id and the caller's value. Only the token's digest is stored, so
someone who can read Valkey still can't use the links.

`<kind>-user:<owner_id>` holds the digest of the owner's latest token. It's used to delete that
token when a new one replaces it, so each owner has at most one live token of each kind.

Both keys expire `ttl` after creation.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from redis.asyncio import Redis

from endless_moe.lib.tokens import new_token, token_digest


@dataclass(frozen=True)
class TokenEntry:
    owner_id: int
    value: str


def _token_key(kind: str, digest: str) -> str:
    return f"{kind}:{digest}"


def _owner_key(kind: str, owner_id: int) -> str:
    return f"{kind}-user:{owner_id}"


def _entry(stored: bytes | str | None) -> TokenEntry | None:
    if stored is None:
        return None
    # the client returns bytes because main.py doesn't set decode_responses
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
    """Store `value` under a new token, replacing the owner's previous one. Returns the token."""
    token = new_token()
    digest = token_digest(token)
    await redis.set(_token_key(kind, digest), f"{owner_id}:{value}", ex=ttl)
    # stores the new digest and returns the old one in one step. with separate steps, two requests
    # at once could both read the same old digest. the token one of them created would then stay
    # valid after the other replaced it
    previous = await redis.set(_owner_key(kind, owner_id), digest, ex=ttl, get=True)
    if previous is not None:
        await redis.delete(_token_key(kind, cast(bytes, previous).decode()))
    return token


async def peek_token(redis: Redis, kind: str, token: str) -> TokenEntry | None:
    """
    Get a token's owner and value without using it up.

    None if it expired, was used or replaced, or its stored value is malformed.
    """
    return _entry(await redis.get(_token_key(kind, token_digest(token))))


async def take_token(redis: Redis, kind: str, token: str) -> TokenEntry | None:
    """
    Use up a token and return its owner and value.

    Only one of two requests at the same time gets it. None if it expired, was used or replaced, or
    its stored value is malformed.
    """
    digest = token_digest(token)
    entry = _entry(await redis.getdel(_token_key(kind, digest)))
    if entry is not None:
        # only deletes the owner's key if it still holds this token's digest. a newer token could
        # have replaced it in the meantime and couldn't be cancelled without that key. DELIFEQ needs
        # Valkey 9.0 or later
        await redis.execute_command(  # type: ignore[no-untyped-call]
            "DELIFEQ", _owner_key(kind, entry.owner_id), digest
        )
    return entry


async def token_pending(redis: Redis, kind: str, owner_id: int) -> bool:
    return bool(await redis.exists(_owner_key(kind, owner_id)))


async def cancel_token(redis: Redis, kind: str, owner_id: int) -> None:
    previous = await redis.getdel(_owner_key(kind, owner_id))
    if previous is not None:
        await redis.delete(_token_key(kind, cast(bytes, previous).decode()))
