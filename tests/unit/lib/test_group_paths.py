from endless_moe.lib.group_paths import GROUP_PATH_MAX_LENGTH, GROUP_PATH_PATTERN


def test_pattern_unchanged() -> None:
    # the groups.path_shape CHECK holds this pattern; changing it needs a migration
    assert GROUP_PATH_PATTERN == r"[a-z0-9]+(_[a-z0-9]+)*(\.[a-z0-9]+(_[a-z0-9]+)*)*"
    assert GROUP_PATH_MAX_LENGTH == 64
