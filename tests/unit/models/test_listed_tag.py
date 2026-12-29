from datetime import UTC, datetime

import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, ListedTag
from endless_moe.models.listed_tag import (
    TAG_DESCRIPTION_MAX_LENGTH,
    TAG_HUES,
    Blocked,
    TagList,
    validate_listed_path,
)
from endless_moe.models.tags import TAG_MAX_LENGTH
from tests.unit.builders import make_listed_tag

RETIRED_AT = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def tag_list() -> TagList:
    return TagList(
        [
            make_listed_tag(path="ask", hue=255),
            make_listed_tag(path="ask.survey"),
            make_listed_tag(path="event", hue=120),
            make_listed_tag(path="event.awards", hue=90, mod_only=True),
            make_listed_tag(path="event.contest", hue=0),
            make_listed_tag(path="ama", mod_only=True),
            make_listed_tag(path="ama.live"),
            make_listed_tag(path="series", any_subtag=True),
            make_listed_tag(path="video", retired_at=RETIRED_AT),
            make_listed_tag(path="video.amv"),
            make_listed_tag(path="old", mod_only=True, retired_at=RETIRED_AT),
        ]
    )


@pytest.mark.parametrize(
    ("tag", "error"),
    [
        ("ask", None),
        ("ask.survey", None),
        ("ask.foo", '"ask" has no sub-tag "foo".'),
        ("ask.survey.foo", '"ask.survey" has no sub-tag "foo".'),
        ("foo", 'Tag "foo" isn\'t on the tag list.'),
        ("asking", 'Tag "asking" isn\'t on the tag list.'),
        ("series.re:zero", None),
        ("series.a.b", None),
        ("video", 'Tag "video" isn\'t on the tag list.'),
        ("video.amv", 'Tag "video.amv" isn\'t on the tag list.'),
        ("event", None),
        ("event.awards", 'Only moderators can add the tag "event.awards".'),
        ("ama.live", 'Only moderators can add the tag "ama.live".'),
        ("spoiler", None),
        ("spoiler.frieren", None),
        ("nsfw.gore", None),
    ],
)
def test_tag_list_error(tag_list: TagList, tag: str, error: str | None) -> None:
    assert tag_list.error(tag) == error


@pytest.mark.parametrize(
    ("path", "may_add_any", "blocked"),
    [
        ("ask", False, None),
        ("video", False, "retired"),
        ("video.amv", True, "retired"),
        ("ama", False, "mod_only"),
        ("ama.live", False, "mod_only"),
        ("ama.live", True, None),
        ("old", False, "retired"),
    ],
)
def test_tag_list_blocked(
    tag_list: TagList, path: str, may_add_any: bool, blocked: Blocked | None
) -> None:
    assert tag_list.blocked(path, may_add_any=may_add_any) == blocked


@pytest.mark.parametrize(
    ("tag", "parent"),
    [
        ("series.", "series"),
        ("series.a.b", "series"),
        ("ask.survey", "ask"),
        ("ask.survey.x", "ask.survey"),
        ("ask", None),
        ("x.y", None),
    ],
)
def test_tag_list_closest_parent(tag_list: TagList, tag: str, parent: str | None) -> None:
    expected = None if parent is None else tag_list.get(parent)
    assert tag_list.closest_parent(tag) is expected


@pytest.mark.parametrize(("may_add_any", "ama_blocked"), [(False, "mod_only"), (True, None)])
def test_tag_list_input_data(may_add_any: bool, ama_blocked: Blocked | None) -> None:
    tag_list = TagList(
        [
            make_listed_tag(path="ask", hue=240, description="A question"),
            make_listed_tag(path="ask.survey"),
            make_listed_tag(path="ama", mod_only=True),
            make_listed_tag(path="series", any_subtag=True, retired_at=RETIRED_AT),
        ]
    )

    assert tag_list.input_data(may_add_any=may_add_any) == {
        "any_tag": may_add_any,
        "max_count": 10,
        "max_length": 200,
        "title_parent": "series",
        "tags": [
            {
                "path": "ama",
                "description": None,
                "hue": None,
                "any_subtag": False,
                "blocked": ama_blocked,
            },
            {
                "path": "ask",
                "description": "A question",
                "hue": 240,
                "any_subtag": False,
                "blocked": None,
            },
            {
                "path": "ask.survey",
                "description": None,
                "hue": 240,
                "any_subtag": False,
                "blocked": None,
            },
            {
                "path": "series",
                "description": None,
                "hue": None,
                "any_subtag": True,
                "blocked": "retired",
            },
        ],
    }


@pytest.mark.parametrize(
    ("tag", "hue"),
    [
        ("ask", 255),
        ("ask.survey", 255),
        ("event.awards", 90),
        ("event.contest", 0),
        ("series.x", None),
        ("foo", None),
    ],
)
def test_tag_list_hue(tag_list: TagList, tag: str, hue: int | None) -> None:
    assert tag_list.hue(tag) == hue


@pytest.mark.parametrize(
    ("path", "parent"), [("video.amv", "video"), ("video", None), ("ask.survey", None)]
)
def test_tag_list_retired_parent(tag_list: TagList, path: str, parent: str | None) -> None:
    assert tag_list.retired_parent(path) == parent


@pytest.mark.parametrize(
    ("path", "parent"),
    [
        ("ask", None),
        ("ask.survey", "ask"),
        ("ask.survey.x", "ask"),
        ("event.awards.x", "event.awards"),
        ("event.contest.x", "event.contest"),
        ("ama.live", None),
    ],
)
def test_tag_list_hue_parent(tag_list: TagList, path: str, parent: str | None) -> None:
    assert tag_list.hue_parent(path) == parent


def test_tag_list_order_and_get() -> None:
    fan_work, sub_tag, fan = (
        make_listed_tag(path="fan work"),
        make_listed_tag(path="fan.x"),
        make_listed_tag(path="fan"),
    )

    tag_list = TagList([fan_work, sub_tag, fan])

    assert tag_list.tags == [fan, sub_tag, fan_work]
    assert tag_list.get("fan.x") is sub_tag
    assert tag_list.get("fan.y") is None


def test_hues() -> None:
    assert len(TAG_HUES) == 20
    assert set(range(0, 360, 15)) - set(TAG_HUES) == {15, 30, 45, 60}


@pytest.mark.parametrize("path", ["official media.short film", "アニメ", "a" * TAG_MAX_LENGTH])
def test_validate_listed_path(path: str) -> None:
    validate_listed_path(path)


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("re:zero", 'Use only letters, digits and spaces, with "." before a sub-tag.'),
        ("sci-fi", 'Use only letters, digits and spaces, with "." before a sub-tag.'),
        ("spoiler", '"spoiler" is built in and can\'t be listed.'),
        ("nsfw.x", '"nsfw" is built in and can\'t be listed.'),
        ("domain", '"domain" is reserved.'),
        ("domain.x", '"domain" is reserved.'),
        ("a..b", 'Tag "a..b" has an empty part; use "." only between words.'),
        ("a" * 201, f'Tag "{"a" * 201}" is over 200 characters.'),
    ],
)
def test_validate_listed_path_rejects(path: str, message: str) -> None:
    with pytest.raises(ValueError) as raised:
        validate_listed_path(path)

    assert str(raised.value) == message


def _listed_tags() -> Table:
    return Base.metadata.tables["listed_tags"]


def test_columns() -> None:
    columns = _listed_tags().c
    assert ListedTag.slug_length == 4
    assert {name: column.nullable for name, column in columns.items()} == {
        "id": False,
        "slug": False,
        "created_at": False,
        "updated_at": False,
        "path": False,
        "description": True,
        "hue": True,
        "any_subtag": False,
        "mod_only": False,
        "retired_at": True,
    }
    assert columns.path.type.length == TAG_MAX_LENGTH  # type: ignore[attr-defined]
    assert columns.description.type.length == TAG_DESCRIPTION_MAX_LENGTH  # type: ignore[attr-defined]
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_listed_tags()).compile(dialect=dialect))
    assert "any_subtag BOOLEAN DEFAULT false NOT NULL" in ddl
    assert "mod_only BOOLEAN DEFAULT false NOT NULL" in ddl


def test_unique_indexes() -> None:
    indexes = {i.name: ([c.name for c in i.columns], i.unique) for i in _listed_tags().indexes}
    assert indexes == {
        "ix_listed_tags_slug": (["slug"], True),
        "ix_listed_tags_path": (["path"], True),
    }
