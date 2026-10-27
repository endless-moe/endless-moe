from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, USERNAME_PATTERN


def test_pattern_unchanged() -> None:
    # the users.username_shape CHECK holds this pattern; changing it needs a migration
    assert USERNAME_PATTERN == "[0-9A-Za-z][0-9A-Za-z_-]{1,23}[0-9A-Za-z]"
    assert (USERNAME_MIN_LENGTH, USERNAME_MAX_LENGTH) == (3, 25)
