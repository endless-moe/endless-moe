import json
from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.email_confirmations import (
    EMAIL_CONFIRMATION_TTL,
    PendingEmail,
    cancel_email_confirmation,
    create_email_confirmation,
    email_confirmation_pending,
    peek_email_confirmation,
    take_email_confirmation,
)
from endless_moe.lib.tokens import token_digest

PENDING = PendingEmail(user_id=7, email_hash="email-hash", note="work")


def _key(token: str) -> str:
    return f"email-confirm:{token_digest(token)}"


def test_ttl() -> None:
    assert timedelta(hours=24) == EMAIL_CONFIRMATION_TTL


async def test_create_stores_hash_and_note(redis: Redis) -> None:
    token = await create_email_confirmation(redis, PENDING)

    stored = await redis.get(_key(token))
    assert isinstance(stored, bytes)
    owner_id, _, value = stored.decode().partition(":")
    assert owner_id == "7"
    assert json.loads(value) == {"email_hash": "email-hash", "note": "work"}
    assert await redis.get("email-confirm-user:7") == token_digest(token).encode()
    assert await redis.ttl(_key(token)) == EMAIL_CONFIRMATION_TTL.total_seconds()


async def test_peek_and_take(redis: Redis) -> None:
    token = await create_email_confirmation(redis, PENDING)

    assert await peek_email_confirmation(redis, token) == PENDING
    assert await take_email_confirmation(redis, token) == PENDING
    assert await take_email_confirmation(redis, token) is None
    assert await peek_email_confirmation(redis, token) is None


async def test_no_note(redis: Redis) -> None:
    token = await create_email_confirmation(redis, PendingEmail(7, "email-hash", None))

    assert await peek_email_confirmation(redis, token) == PendingEmail(7, "email-hash", None)


async def test_unreadable(redis: Redis) -> None:
    await redis.set(_key("bad-json"), "7:garbage")
    await redis.set(_key("missing-field"), '7:{"email_hash": "h"}')
    await redis.set(_key("extra-field"), '7:{"user_id": 8, "email_hash": "h", "note": null}')
    await redis.set(_key("not-an-object"), "7:[1]")
    await redis.set(_key("taken"), "7:garbage")

    assert await peek_email_confirmation(redis, "bad-json") is None
    assert await peek_email_confirmation(redis, "missing-field") is None
    assert await peek_email_confirmation(redis, "extra-field") is None
    assert await peek_email_confirmation(redis, "not-an-object") is None
    assert await take_email_confirmation(redis, "taken") is None


async def test_pending_and_cancel(redis: Redis) -> None:
    token = await create_email_confirmation(redis, PENDING)

    assert await email_confirmation_pending(redis, 7) is True

    await cancel_email_confirmation(redis, 7)

    assert await email_confirmation_pending(redis, 7) is False
    assert await peek_email_confirmation(redis, token) is None
    assert await redis.dbsize() == 0
