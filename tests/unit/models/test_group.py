import pytest
from sqlalchemy import String, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.lib.group_paths import GROUP_PATH_MAX_LENGTH, GROUP_PATH_PATTERN
from endless_moe.models import Base
from endless_moe.models.group import GROUP_DESCRIPTION_MAX_LENGTH, Group, validate_group_path
from endless_moe.models.viewer import Viewer, ViewerBan


def _groups() -> Table:
    return Base.metadata.tables["groups"]


def _viewer(
    *, is_admin: bool = False, grants: frozenset[str] = frozenset(), ban: ViewerBan | None = None
) -> Viewer:
    return Viewer(id=7, username="alice", is_admin=is_admin, grants=grants, ban=ban)


@pytest.mark.parametrize(
    "path",
    ["anime", "anime.episodes", "light_novels", "a1.b2_c3.d", "a" * GROUP_PATH_MAX_LENGTH],
)
def test_validate_group_path_accepts(path: str) -> None:
    validate_group_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "Anime",
        "anime.",
        ".anime",
        "anime..episodes",
        "_anime",
        "anime_",
        "anime__x",
        "anime-x",
        "anime x",
        "ánime",
        "anime\n",
        "a" * (GROUP_PATH_MAX_LENGTH + 1),
    ],
)
def test_validate_group_path_rejects(path: str) -> None:
    with pytest.raises(ValueError):
        validate_group_path(path)


def test_path_shape_checked_in_db() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_groups()).compile(dialect=dialect))
    assert "ck_groups_path_shape" in ddl
    assert GROUP_PATH_PATTERN in ddl


def test_path_unique() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_groups()).compile(dialect=dialect))
    assert "CONSTRAINT uq_groups_path UNIQUE (path)" in ddl


def test_column_caps() -> None:
    path_type = _groups().c.path.type
    description_type = _groups().c.short_description.type
    assert isinstance(path_type, String)
    assert isinstance(description_type, String)
    assert path_type.length == GROUP_PATH_MAX_LENGTH
    assert description_type.length == GROUP_DESCRIPTION_MAX_LENGTH
    assert _groups().c.short_description.nullable


def test_restricted_defaults_false() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_groups()).compile(dialect=dialect))
    assert "restricted BOOLEAN DEFAULT false NOT NULL" in ddl


@pytest.mark.parametrize(
    ("restricted", "viewer", "allowed"),
    [
        (False, _viewer(), True),
        (True, _viewer(), False),
        (True, _viewer(grants=frozenset({"post.edit_tags"})), False),
        (True, _viewer(grants=frozenset({"post.restricted"})), True),
        (True, _viewer(grants=frozenset({"all"})), True),
        (True, _viewer(is_admin=True), True),
        (False, _viewer(ban=ViewerBan(id=1, expires_at=None)), False),
        (
            True,
            _viewer(grants=frozenset({"post.restricted"}), ban=ViewerBan(id=1, expires_at=None)),
            False,
        ),
    ],
)
def test_may_post(restricted: bool, viewer: Viewer, allowed: bool) -> None:
    assert Group(path="anime", restricted=restricted).may_post(viewer) is allowed
