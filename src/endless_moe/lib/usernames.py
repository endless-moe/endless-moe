"""Username shape, shared by `models.user` and the Markdown `@user` links."""

import hashlib

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 25

# letters, digits, hyphens and underscores. both ends are alphanumeric so `-name` can't pass for
# `name`. validate_username, the CHECK constraint and Markdown `@user` links all use this. changing
# it or the lengths needs a hand-written migration that recreates username_shape because
# autogenerate and `alembic check` don't compare CHECK bodies
USERNAME_PATTERN = (
    f"[0-9A-Za-z][0-9A-Za-z_-]{{{USERNAME_MIN_LENGTH - 2},{USERNAME_MAX_LENGTH - 2}}}[0-9A-Za-z]"
)


def username_hash(username: str) -> bytes:
    """Return the key of a username in `reserved_usernames`."""
    return hashlib.sha256(username.lower().encode()).digest()
