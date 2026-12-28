import pytest
from sqlalchemy import String, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.lib.group_paths import GROUP_PATH_MAX_LENGTH, GROUP_PATH_PATTERN
from endless_moe.models import Base
from endless_moe.models.group import GROUP_DESCRIPTION_MAX_LENGTH, Group, validate_group_path
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from tests.unit.builders import make_viewer


def _groups() -> Table:
    return Base.metadata.tables["groups"]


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
        (False, make_viewer(), True),
        (True, make_viewer(), False),
        (True, make_viewer(Grant.EDIT_TAGS), False),
        (True, make_viewer(Grant.POST_RESTRICTED), True),
        (True, make_viewer(Grant.ALL), True),
        (True, make_viewer(is_admin=True), True),
        (False, make_viewer(banned=True), False),
        (True, make_viewer(Grant.POST_RESTRICTED, banned=True), False),
    ],
)
def test_may_post(restricted: bool, viewer: Viewer, allowed: bool) -> None:
    assert Group(path="anime", restricted=restricted).may_post(viewer) is allowed
