from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from endless_moe.models.tags import TAG_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import tags as tags_module
from endless_moe.services.tags import (
    added_comment_tags_error,
    added_post_tags_error,
    normalize_tags,
    parse_tag,
)
from tests.unit.builders import make_listed_tag, make_viewer
from tests.unit.mocks import patch_calls

MEMBER = make_viewer()
TAGGER = make_viewer(Grant.EDIT_TAGS)
# can change the tag list but can't add mod-only tags to posts
LIST_EDITOR = make_viewer(Grant.TAGS_MANAGE)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(monkeypatch, tags_module, "list_listed_tags")
    calls.list_listed_tags.return_value = [
        make_listed_tag(path="news"),
        make_listed_tag(path="ama", mod_only=True),
    ]
    return calls


@pytest.mark.parametrize(
    ("raw", "tags"),
    [
        ("", []),
        ("Spoilers\r\nCross Game\r\n", ["spoiler", "cross game"]),
        ("  Studio . Kyoto   Animation  ", ["studio.kyoto animation"]),
        ("light_novel", ["light novel"]),
        # full-width letters, which NFKC folds to ASCII
        ("Ｆｒｉｅｒｅｎ", ["frieren"]),  # noqa: RUF001
        ("a\n\n   \nb", ["a", "b"]),
        ("dupe\nDUPE\nother\ndupe", ["dupe", "other"]),
        ("hero's party, quiet life", ["hero's party, quiet life"]),
        ("Spoilers.Frieren", ["spoiler.frieren"]),
        ("spoilers", ["spoiler"]),
        ("spoilers.frieren\nspoiler.frieren", ["spoiler.frieren"]),
        ("frieren.spoilers", ["frieren.spoilers"]),
        # left for validate_tags to refuse
        ("a..b\n.", ["a..b", "."]),
    ],
)
def test_normalize_tags(raw: str, tags: list[str]) -> None:
    assert normalize_tags(raw) == tags


@pytest.mark.parametrize(
    ("raw", "tag"),
    [
        ("Series.Frieren", "series.frieren"),
        ("spoilers.x", "spoiler.x"),
        ("series.re:zero", "series.re:zero"),
        ("series.葬送のフリーレン", "series.葬送のフリーレン"),
    ],
)
def test_parse_tag(raw: str, tag: str) -> None:
    assert parse_tag(raw) == tag


@pytest.mark.parametrize("raw", ["", " ", "a\nb", "a..b", "a\x00", "x" * (TAG_MAX_LENGTH + 1)])
def test_parse_tag_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_tag(raw)


@pytest.mark.parametrize(
    ("actor", "old", "new", "error"),
    [
        (MEMBER, [], ["news", "spoiler"], None),
        (MEMBER, [], ["news", "foo", "ama"], 'Tag "foo" isn\'t on the tag list.'),
        (MEMBER, [], ["ama", "foo"], 'Only moderators can add the tag "ama".'),
        (MEMBER, ["foo"], ["foo", "news"], None),
        (MEMBER, ["ama"], ["ama", "news"], None),
        (LIST_EDITOR, [], ["ama"], 'Only moderators can add the tag "ama".'),
        (TAGGER, [], ["foo", "domain.x"], 'Tag "domain.x" isn\'t on the tag list.'),
    ],
)
async def test_added_post_tags_error(
    session: MagicMock,
    calls: SimpleNamespace,
    actor: Viewer,
    old: list[str],
    new: list[str],
    error: str | None,
) -> None:
    assert await added_post_tags_error(session, actor=actor, old=old, new=new) == error
    calls.list_listed_tags.assert_awaited_once_with(session)


@pytest.mark.parametrize(
    ("actor", "old", "new"),
    [
        (MEMBER, ["foo", "ama"], []),
        (MEMBER, ["foo", "ama"], ["foo"]),
        (MEMBER, ["foo", "ama"], ["ama", "foo"]),
        (TAGGER, [], ["ama"]),
        (TAGGER, [], ["foo"]),
        (TAGGER, ["domain.x"], ["domain.x", "foo"]),
    ],
)
async def test_added_post_tags_error_nothing_to_check(
    session: MagicMock,
    calls: SimpleNamespace,
    actor: Viewer,
    old: list[str],
    new: list[str],
) -> None:
    assert await added_post_tags_error(session, actor=actor, old=old, new=new) is None
    calls.list_listed_tags.assert_not_awaited()


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ([], [], None),
        ([], ["spoiler", "spoiler.frieren", "nsfw"], None),
        ([], ["spoiler", "news"], "Comments can only have spoiler and NSFW tags."),
        (["news"], ["news", "nsfw"], None),
        (["news"], ["news", "merch"], "Comments can only have spoiler and NSFW tags."),
    ],
)
def test_added_comment_tags_error(old: list[str], new: list[str], error: str | None) -> None:
    assert added_comment_tags_error(old=old, new=new) == error
