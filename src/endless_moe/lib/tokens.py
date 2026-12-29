"""
Random tokens and the digests stored in their place.

One SHA-256 pass is enough because tokens can't be guessed. Secrets that people choose, like
passwords, should use `hashing`.
"""

import hashlib
import secrets

TOKEN_BYTES = 32  # 256 bits: unguessable


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_digest(token: str) -> str:
    """Return the digest to store instead of the token so a db leak doesn't expose tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
