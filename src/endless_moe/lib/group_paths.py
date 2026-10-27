"""Group path shape, shared by `models.group` and the Markdown `~group` links."""

GROUP_PATH_MAX_LENGTH = 64

# dot-separated segments of lowercase letters and digits, single underscores inside. Every
# segment is a valid ltree label, so the column can become ltree with a plain cast and no
# value changes.
# Shared by validate_group_path, the CHECK constraint and the Markdown `~group` rule so they
# can't drift. Changing it needs a hand-written migration recreating path_shape; autogenerate
# and `alembic check` don't compare CHECK bodies.
_SEGMENT = "[a-z0-9]+(_[a-z0-9]+)*"
GROUP_PATH_PATTERN = rf"{_SEGMENT}(\.{_SEGMENT})*"
