"""Short random public identifiers, exposed in URLs in place of sequential ids or UUIDs."""

import secrets

# Crockford base32 (no i/l/o/u), lowercase only so each slug has one spelling in URLs
SLUG_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def generate_slug(length: int) -> str:
    """Return a random, non-sequential public identifier of `length` characters."""
    return "".join(secrets.choice(SLUG_ALPHABET) for _ in range(length))
