"""
Opaque random tokens and their stored digests.

Tokens are random and unguessable, so one SHA-256 pass is sufficient; human-chosen secrets
like passwords should use `hashing`.
"""

import hashlib
import secrets

TOKEN_BYTES = 32  # 256 bits: unguessable


def new_token() -> str:
    """Return a fresh URL-safe token, suitable for a cookie value."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_digest(token: str) -> str:
    """Return the hex SHA-256 of a token; store this instead so a db leak doesn't expose tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
