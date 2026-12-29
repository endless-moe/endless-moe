import hashlib

from endless_moe.lib.usernames import (
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    USERNAME_PATTERN,
    username_hash,
)


def test_pattern_unchanged() -> None:
    # the users.username_shape CHECK has a copy of this pattern, so changing it needs a migration
    assert USERNAME_PATTERN == "[0-9A-Za-z][0-9A-Za-z_-]{1,23}[0-9A-Za-z]"
    assert (USERNAME_MIN_LENGTH, USERNAME_MAX_LENGTH) == (3, 25)


def test_username_hash() -> None:
    digest = username_hash("Admin")

    assert digest == hashlib.sha256(b"admin").digest()
    assert len(digest) == 32


def test_username_hash_case_insensitive() -> None:
    assert username_hash("ENDLESS_moe") == username_hash("endless_moe")
