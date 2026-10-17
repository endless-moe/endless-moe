"""Argon2id hashing for low-entropy secrets, NFKC-normalized before hashing or verifying."""

import asyncio
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# library defaults track current guidance; test_hashing pins them so an upgrade that moves
# them fails CI
_hasher = PasswordHasher()

# oversized secrets are rejected by verify_secret, so this must never shrink
MAX_SECRET_BYTES = 1024


def normalize_secret(secret: str) -> str:
    """
    Return `secret` in NFKC form, as hashed and verified (per NIST SP 800-63B).

    Folds look-alikes from different devices: decomposed accents, fullwidth IME input,
    ligatures. Changing the form locks out existing users without a migration.
    """
    return unicodedata.normalize("NFKC", secret)


def _is_oversized(secret: str) -> bool:
    # counts utf-8 bytes, the same encoding the hasher uses
    return len(secret.encode("utf-8")) > MAX_SECRET_BYTES


async def hash_secret(secret: str) -> str:
    """
    Return a hash that embeds its salt and parameters.

    Old hashes still verify after a parameter change. Runs on a worker thread to avoid
    blocking. Raises `ValueError` on an oversized or unencodable secret; callers must
    validate first.
    """
    secret = normalize_secret(secret)
    if _is_oversized(secret):
        raise ValueError(f"A secret may not exceed {MAX_SECRET_BYTES} bytes.")
    return await asyncio.to_thread(_hasher.hash, secret)


async def verify_secret(*, secret: str, hashed: str) -> bool:
    """
    Return whether `secret` produced `hashed`.

    Every failure, including a corrupt hash or invalid Unicode, returns `False`.
    """
    try:
        secret = normalize_secret(secret)
        if _is_oversized(secret):
            return False
        return await asyncio.to_thread(_hasher.verify, hashed, secret)
    except VerificationError, InvalidHashError, UnicodeEncodeError:
        return False


def needs_rehash(hashed: str) -> bool:
    """
    Return whether `hashed` used outdated parameters.

    Call only after a successful verify; raises on a corrupt hash.
    """
    return _hasher.check_needs_rehash(hashed)
