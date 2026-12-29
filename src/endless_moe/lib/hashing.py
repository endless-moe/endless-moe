"""Argon2id hashing for low-entropy secrets, NFKC-normalized before hashing or verifying."""

import asyncio
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# library defaults follow current guidance. test_hashing fails if an upgrade changes them
_hasher = PasswordHasher()

# verify_secret rejects longer secrets, so lowering this can lock out existing users
MAX_SECRET_BYTES = 1024


def normalize_secret(secret: str) -> str:
    """
    Convert a secret to NFKC form for hashing and verifying, per NIST SP 800-63B.

    Devices can encode the same password differently, such as accents, fullwidth input or ligatures.
    Changing the form locks out existing users without a migration.
    """
    return unicodedata.normalize("NFKC", secret)


def _is_oversized(secret: str) -> bool:
    # counts utf-8 bytes, the same encoding the hasher uses
    return len(secret.encode("utf-8")) > MAX_SECRET_BYTES


async def hash_secret(secret: str) -> str:
    """
    Hash a secret on a worker thread to avoid blocking.

    The hash includes its salt and parameters, so old hashes still verify after a parameter change.
    Callers must validate the secret first. One that's too long or can't be encoded is a
    `ValueError`.
    """
    secret = normalize_secret(secret)
    if _is_oversized(secret):
        raise ValueError(f"A secret may not exceed {MAX_SECRET_BYTES} bytes.")
    return await asyncio.to_thread(_hasher.hash, secret)


async def verify_secret(*, secret: str, hashed: str) -> bool:
    """Check a secret against a hash. A corrupt hash or invalid Unicode counts as a mismatch."""
    try:
        secret = normalize_secret(secret)
        if _is_oversized(secret):
            return False
        return await asyncio.to_thread(_hasher.verify, hashed, secret)
    except VerificationError, InvalidHashError, UnicodeEncodeError:
        return False


def needs_rehash(hashed: str) -> bool:
    """
    Check if a hash uses outdated parameters.

    Only call this after a successful verify because a corrupt hash raises.
    """
    return _hasher.check_needs_rehash(hashed)
