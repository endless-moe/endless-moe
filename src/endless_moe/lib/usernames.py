"""Username shape, shared by `models.user` and the Markdown `@user` links."""

import hashlib

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 25

# letters, digits, hyphen, underscore; alphanumeric at both ends so `-name` can't pass for
# `name`. Shared by validate_username, the CHECK constraint and the Markdown `@user` rule so
# they can't drift. Changing this or the lengths needs a hand-written migration recreating
# username_shape; autogenerate and `alembic check` don't compare CHECK bodies, so the db keeps
# the old rule.
USERNAME_PATTERN = (
    f"[0-9A-Za-z][0-9A-Za-z_-]{{{USERNAME_MIN_LENGTH - 2},{USERNAME_MAX_LENGTH - 2}}}[0-9A-Za-z]"
)


def username_hash(username: str) -> bytes:
    """SHA-256 of the lowercased username, the key of `reserved_usernames`."""
    return hashlib.sha256(username.lower().encode()).digest()
