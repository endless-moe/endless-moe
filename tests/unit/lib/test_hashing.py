"""Hashing is slow by design (~50-100ms each), so keep hash count per test minimal."""

import pytest
from argon2 import PasswordHasher, Type
from argon2.low_level import ARGON2_VERSION

from endless_moe.lib.hashing import (
    MAX_SECRET_BYTES,
    _hasher,
    hash_secret,
    needs_rehash,
    normalize_secret,
    verify_secret,
)

SECRET = "anime was a mistake"


async def test_verify_correct_secret() -> None:
    hashed = await hash_secret(SECRET)

    assert await verify_secret(secret=SECRET, hashed=hashed) is True


async def test_verify_wrong_secret_fails() -> None:
    hashed = await hash_secret(SECRET)

    assert await verify_secret(secret="something else", hashed=hashed) is False


async def test_hash_salted_per_call() -> None:
    # per-hash salt: a shared one would make equal secrets visibly equal in the column
    assert await hash_secret(SECRET) != await hash_secret(SECRET)


async def test_hash_argon2id() -> None:
    assert (await hash_secret(SECRET)).startswith("$argon2id$")


def test_hasher_parameters_pinned() -> None:
    # fails when a library upgrade changes a default; update these values to adopt it
    assert _hasher.type is Type.ID
    assert _hasher.time_cost == 3
    assert _hasher.memory_cost == 65536  # KiB, so 64 MiB
    assert _hasher.parallelism == 4
    assert _hasher.hash_len == 32
    assert _hasher.salt_len == 16
    # a version bump marks every stored hash as needing rehash
    assert ARGON2_VERSION == 19
    # _is_oversized counts utf-8 bytes; must match the encoding the hasher uses
    assert _hasher.encoding == "utf-8"


async def test_verify_unparseable_hash_fails() -> None:
    # raises InvalidHashError, which is not a VerificationError
    assert await verify_secret(secret=SECRET, hashed="not a hash at all") is False


async def test_verify_non_ascii_hash_fails() -> None:
    # verify ASCII-encodes the hash first, raising UnicodeEncodeError before InvalidHashError
    assert await verify_secret(secret=SECRET, hashed="$argon2id$v=19$café") is False


async def test_verify_unencodable_secret_fails() -> None:
    # a lone surrogate fails utf-8 encoding inside the size check
    hashed = await hash_secret(SECRET)

    assert await verify_secret(secret="\ud800", hashed=hashed) is False


def _hash_with_weaker_parameters(secret: str) -> str:
    # stands in for a row written under an older config; cheap to keep the test fast
    return PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(secret)


async def test_verify_old_parameters() -> None:
    hashed = _hash_with_weaker_parameters(SECRET)

    assert await verify_secret(secret=SECRET, hashed=hashed) is True


def test_needs_rehash_old_parameters() -> None:
    assert needs_rehash(_hash_with_weaker_parameters(SECRET)) is True


async def test_needs_rehash_current_parameters_false() -> None:
    assert needs_rehash(await hash_secret(SECRET)) is False


async def test_hash_oversized_raises() -> None:
    with pytest.raises(ValueError):
        await hash_secret("a" * (MAX_SECRET_BYTES + 1))


async def test_hash_at_size_limit() -> None:
    assert (await hash_secret("a" * MAX_SECRET_BYTES)).startswith("$argon2id$")


async def test_size_limit_counts_bytes() -> None:
    over_once_encoded = "\U0001f600" * (MAX_SECRET_BYTES // 4 + 1)
    assert len(over_once_encoded) < MAX_SECRET_BYTES

    with pytest.raises(ValueError):
        await hash_secret(over_once_encoded)


async def test_verify_oversized_fails() -> None:
    # no stored hash can come from an oversized secret, and raising would be a 500 on demand
    hashed = await hash_secret(SECRET)

    assert await verify_secret(secret="a" * (MAX_SECRET_BYTES + 1), hashed=hashed) is False


@pytest.mark.parametrize(
    ("secret", "normalized"),
    [
        ("cafe\u0301", "caf\u00e9"),  # decomposed accent composes
        ("\uff50\uff41\uff53\uff53", "pass"),  # fullwidth, e.g. from a Japanese IME
        ("\ufb01x", "fix"),  # ligature
        ("\u00a0a\u3000", " a "),  # non-ASCII spaces become ASCII
        ("caf\u00e9", "caf\u00e9"),  # already normal is untouched
    ],
)
def test_normalize_secret_nfkc(secret: str, normalized: str) -> None:
    assert normalize_secret(secret) == normalized


async def test_verify_matches_across_normal_forms() -> None:
    hashed = await hash_secret("cafe\u0301 \uff50\uff41\uff53\uff53")

    assert await verify_secret(secret="caf\u00e9 pass", hashed=hashed) is True


async def test_size_limit_counts_normalized_bytes() -> None:
    # U+FDFA is 3 bytes but normalizes to 18 characters (33 bytes)
    expands = "\ufdfa" * 40
    assert len(expands.encode("utf-8")) < MAX_SECRET_BYTES

    with pytest.raises(ValueError):
        await hash_secret(expands)
