from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import IntegrityError

from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction, ModActionEntry
from endless_moe.models.user_grant import Grant
from endless_moe.services import tag_list as tag_list_module
from endless_moe.services.tag_list import (
    DESCRIPTION_CONTROL,
    DESCRIPTION_TOO_LONG,
    HUE_UNKNOWN,
    PATH_BLANK,
    PATH_MULTIPLE,
    PATH_UNIQUE_INDEX,
    ListedTagInvalid,
    ListedTagNotFound,
    TagListService,
)
from tests.unit.builders import make_listed_tag, make_viewer
from tests.unit.mocks import patch_calls, unique_violation

ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
EARLIER = datetime(2026, 12, 20, tzinfo=UTC)
EDITOR = make_viewer(Grant.TAGS_MANAGE, id=8)
# can add mod-only tags to posts but can't change the list
TAGGER = make_viewer(Grant.EDIT_TAGS, id=8)
FIELDS: dict[str, Any] = {"description": "", "hue": None, "any_subtag": False, "mod_only": False}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        tag_list_module,
        "list_listed_tags",
        "get_listed_tag",
        "create_listed_tag",
        "record_mod_action",
        "record_audit_event",
    )
    calls.list_listed_tags.return_value = [
        make_listed_tag(id=1, slug="offi", path="official media"),
        make_listed_tag(id=2, slug="vide", path="video", retired_at=EARLIER),
    ]
    calls.get_listed_tag.return_value = make_listed_tag(slug="ab12", path="ask")
    calls.create_listed_tag.return_value = make_listed_tag(id=3, slug="newt")
    calls.record_mod_action.return_value = ModActionEntry(id=90, slug="act12")
    return calls


@pytest.fixture
def service(session: MagicMock) -> TagListService:
    return TagListService(session)


def _logged(session: MagicMock, calls: SimpleNamespace, action: ModAction, details: object) -> None:
    calls.record_mod_action.assert_awaited_once_with(
        session, action=action, actor_id=8, details=details
    )
    calls.record_audit_event.assert_called_once_with(
        session,
        action=AuditAction(action.value),
        origin=ORIGIN,
        actor_id=8,
        details={"mod_action_id": 90},
    )
    session.commit.assert_awaited_once()


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("manage", {}),
        ("add", {"path": "x", **FIELDS, "origin": ORIGIN}),
        ("edit", {"slug": "ab12", **FIELDS, "origin": ORIGIN}),
        ("set_retired", {"slug": "ab12", "retired": True, "origin": ORIGIN}),
    ],
    ids=["manage", "add", "edit", "retire"],
)
async def test_needs_grant(
    service: TagListService,
    session: MagicMock,
    calls: SimpleNamespace,
    method: str,
    arguments: dict[str, Any],
) -> None:
    with pytest.raises(NotAllowed):
        await getattr(service, method)(actor=TAGGER, **arguments)

    calls.list_listed_tags.assert_not_awaited()
    calls.get_listed_tag.assert_not_awaited()
    calls.create_listed_tag.assert_not_awaited()
    _nothing_written(session, calls)


async def test_tag_list(
    service: TagListService, session: MagicMock, calls: SimpleNamespace
) -> None:
    tag_list = await service.tag_list()

    assert [tag.path for tag in tag_list.tags] == ["official media", "video"]
    calls.list_listed_tags.assert_awaited_once_with(session)


async def test_manage(service: TagListService, calls: SimpleNamespace) -> None:
    tag_list = await service.manage(EDITOR)

    assert tag_list.tags == calls.list_listed_tags.return_value


async def test_add(service: TagListService, session: MagicMock, calls: SimpleNamespace) -> None:
    tag = await service.add(
        actor=EDITOR,
        path=" Official_Media . Short_Film ",
        description="  Short films ",
        hue=75,
        any_subtag=True,
        mod_only=True,
        origin=ORIGIN,
    )

    assert tag is calls.create_listed_tag.return_value
    calls.create_listed_tag.assert_awaited_once_with(
        session,
        path="official media.short film",
        description="Short films",
        hue=75,
        any_subtag=True,
        mod_only=True,
    )
    _logged(session, calls, ModAction.TAG_ADDED, {"path": "official media.short film"})


@pytest.mark.parametrize("path", ["fanart", "video.amv"], ids=["root", "retired_parent"])
async def test_add_blank_description(
    service: TagListService, session: MagicMock, calls: SimpleNamespace, path: str
) -> None:
    await service.add(
        actor=EDITOR, path=path, **dict[str, Any](FIELDS, description="  "), origin=ORIGIN
    )

    calls.create_listed_tag.assert_awaited_once_with(
        session, path=path, description=None, hue=None, any_subtag=False, mod_only=False
    )


@pytest.mark.parametrize(
    ("typed", "errors"),
    [
        ({"path": "  "}, {"path": PATH_BLANK}),
        ({"path": "news\nmerch"}, {"path": PATH_MULTIPLE}),
        (
            {"path": "sci-fi"},
            {"path": 'Use only letters, digits and spaces, with "." before a sub-tag.'},
        ),
        ({"path": "Spoilers.x"}, {"path": '"spoiler" is built in and can\'t be listed.'}),
        ({"path": "fan work.comic"}, {"path": 'Add "fan work" first.'}),
        ({"path": "official media.a.b"}, {"path": 'Add "official media.a" first.'}),
        ({"path": "Official_Media"}, {"path": '"official media" is already on the list.'}),
        ({"path": "video"}, {"path": '"video" is already on the list.'}),
        ({"description": "x" * 201}, {"description": DESCRIPTION_TOO_LONG}),
        ({"description": "a\nb"}, {"description": DESCRIPTION_CONTROL}),
        ({"hue": 30}, {"hue": HUE_UNKNOWN}),
        (
            {"path": "", "description": "a\tb", "hue": 361},
            {"path": PATH_BLANK, "description": DESCRIPTION_CONTROL, "hue": HUE_UNKNOWN},
        ),
    ],
)
async def test_add_invalid(
    service: TagListService,
    session: MagicMock,
    calls: SimpleNamespace,
    typed: dict[str, Any],
    errors: dict[str, str],
) -> None:
    fields: dict[str, Any] = {
        "path": "News",
        "description": "Kept",
        "hue": 75,
        "any_subtag": True,
        "mod_only": True,
    } | typed

    with pytest.raises(ListedTagInvalid) as raised:
        await service.add(actor=EDITOR, **fields, origin=ORIGIN)

    assert raised.value.errors == errors
    assert raised.value.values == fields
    calls.create_listed_tag.assert_not_awaited()
    _nothing_written(session, calls)


async def test_add_at_limit(service: TagListService, calls: SimpleNamespace) -> None:
    await service.add(
        actor=EDITOR,
        path="news",
        **dict[str, Any](FIELDS, description="x" * 200, hue=0),
        origin=ORIGIN,
    )

    calls.create_listed_tag.assert_awaited_once()


async def test_add_twice_at_once(
    service: TagListService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.create_listed_tag.side_effect = unique_violation(PATH_UNIQUE_INDEX)

    with pytest.raises(ListedTagInvalid) as raised:
        await service.add(actor=EDITOR, path="News", **FIELDS, origin=ORIGIN)

    assert raised.value.errors == {"path": '"news" is already on the list.'}
    assert raised.value.values == {"path": "News", **FIELDS}
    session.begin_nested.assert_called_once_with()
    session.rollback.assert_not_awaited()
    _nothing_written(session, calls)


async def test_add_other_constraint(
    service: TagListService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.create_listed_tag.side_effect = unique_violation("ix_other")

    with pytest.raises(IntegrityError):
        await service.add(actor=EDITOR, path="news", **FIELDS, origin=ORIGIN)

    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("typed", "changes"),
    [
        ({"hue": 255}, {"hue": {"old": None, "new": 255}}),
        (
            {"description": " Questions ", "any_subtag": True, "mod_only": True},
            {
                "description": {"old": None, "new": "Questions"},
                "any_subtag": {"old": False, "new": True},
                "mod_only": {"old": False, "new": True},
            },
        ),
    ],
    ids=["hue", "others"],
)
async def test_edit(
    service: TagListService,
    session: MagicMock,
    calls: SimpleNamespace,
    typed: dict[str, Any],
    changes: dict[str, dict[str, Any]],
) -> None:
    # retired tags can be edited too
    calls.get_listed_tag.return_value.retired_at = EARLIER

    tag = await service.edit(actor=EDITOR, slug="AB12", **(FIELDS | typed), origin=ORIGIN)

    assert tag is calls.get_listed_tag.return_value
    assert {field: getattr(tag, field) for field in changes} == {
        field: change["new"] for field, change in changes.items()
    }
    assert tag.retired_at == EARLIER
    calls.get_listed_tag.assert_awaited_once_with(session, "AB12", lock=True)
    _logged(session, calls, ModAction.TAG_EDITED, {"path": "ask", "changes": changes})


async def test_edit_clears_fields(
    service: TagListService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_listed_tag.return_value = make_listed_tag(description="Questions", hue=0)

    tag = await service.edit(actor=EDITOR, slug="ab12", **FIELDS, origin=ORIGIN)

    assert (tag.description, tag.hue) == (None, None)
    changes = {"description": {"old": "Questions", "new": None}, "hue": {"old": 0, "new": None}}
    _logged(session, calls, ModAction.TAG_EDITED, {"path": "ask", "changes": changes})


async def test_edit_unchanged(
    service: TagListService, session: MagicMock, calls: SimpleNamespace
) -> None:
    tag = await service.edit(
        actor=EDITOR, slug="ab12", **dict[str, Any](FIELDS, description=" "), origin=ORIGIN
    )

    assert tag is calls.get_listed_tag.return_value
    _nothing_written(session, calls)


async def test_edit_invalid(
    service: TagListService, session: MagicMock, calls: SimpleNamespace
) -> None:
    fields: dict[str, Any] = {
        "description": "x" * 201,
        "hue": 15,
        "any_subtag": True,
        "mod_only": True,
    }

    with pytest.raises(ListedTagInvalid) as raised:
        await service.edit(actor=EDITOR, slug="ab12", **fields, origin=ORIGIN)

    assert raised.value.errors == {"description": DESCRIPTION_TOO_LONG, "hue": HUE_UNKNOWN}
    assert raised.value.values == fields
    assert calls.get_listed_tag.return_value.mod_only is False
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("method", "arguments"),
    [("edit", FIELDS), ("set_retired", {"retired": True})],
    ids=["edit", "retire"],
)
async def test_unknown_slug(
    service: TagListService,
    session: MagicMock,
    calls: SimpleNamespace,
    method: str,
    arguments: dict[str, Any],
) -> None:
    calls.get_listed_tag.return_value = None

    with pytest.raises(ListedTagNotFound):
        await getattr(service, method)(actor=EDITOR, slug="nope", **arguments, origin=ORIGIN)

    _nothing_written(session, calls)


async def test_retire(service: TagListService, session: MagicMock, calls: SimpleNamespace) -> None:
    tag = await service.set_retired(actor=EDITOR, slug="ab12", retired=True, origin=ORIGIN)

    assert tag is calls.get_listed_tag.return_value
    assert tag.retired_at is not None
    calls.get_listed_tag.assert_awaited_once_with(session, "ab12", lock=True)
    _logged(session, calls, ModAction.TAG_RETIRED, {"path": "ask"})


async def test_restore(service: TagListService, session: MagicMock, calls: SimpleNamespace) -> None:
    calls.get_listed_tag.return_value.retired_at = EARLIER

    tag = await service.set_retired(actor=EDITOR, slug="ab12", retired=False, origin=ORIGIN)

    assert tag.retired_at is None
    _logged(session, calls, ModAction.TAG_RESTORED, {"path": "ask"})


@pytest.mark.parametrize(
    ("retired", "retired_at"), [(True, EARLIER), (False, None)], ids=["retired", "active"]
)
async def test_set_retired_unchanged(
    service: TagListService,
    session: MagicMock,
    calls: SimpleNamespace,
    retired: bool,
    retired_at: datetime | None,
) -> None:
    calls.get_listed_tag.return_value.retired_at = retired_at

    tag = await service.set_retired(actor=EDITOR, slug="ab12", retired=retired, origin=ORIGIN)

    assert tag.retired_at == retired_at
    _nothing_written(session, calls)
