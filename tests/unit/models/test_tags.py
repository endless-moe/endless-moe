import pytest

from endless_moe.models.tags import (
    TAG_MAX_LENGTH,
    TAGS_MAX_COUNT,
    concealing_tags,
    covers,
    gate_label,
    series_titles,
    tag_kind,
    validate_tags,
)


@pytest.mark.parametrize(
    "tags",
    [
        [],
        ["spoilers"],
        [
            "spoilers.banished from the hero's party, "
            "i decided to live a quiet life in the countryside"
        ],
        ["lucky☆star", "re:zero", "fate/stay night", "呪術廻戦", "studio.kyoto animation"],
        ["a" * TAG_MAX_LENGTH],
        [f"tag {n}" for n in range(TAGS_MAX_COUNT)],
    ],
)
def test_accepts(tags: list[str]) -> None:
    validate_tags(tags)


@pytest.mark.parametrize(
    "tags",
    [
        [f"tag {n}" for n in range(TAGS_MAX_COUNT + 1)],
        ["a" * (TAG_MAX_LENGTH + 1)],
        ["a..b"],
        [".a"],
        ["a."],
        ["."],
        ["a . b"],
        [" a"],
        ["tab\there"],
        ["nul\x00byte"],
        ["zero\u200bwidth"],
        ["no\u00a0break"],
    ],
)
def test_rejects(tags: list[str]) -> None:
    with pytest.raises(ValueError):
        validate_tags(tags)


def test_names_offending_tag() -> None:
    with pytest.raises(ValueError, match=r'"a\.\.b"'):
        validate_tags(["fine", "a..b"])


def test_count_message_names_no_kind() -> None:
    with pytest.raises(ValueError, match=r"^At most 10 tags\.$"):
        validate_tags([f"tag {n}" for n in range(11)])


@pytest.mark.parametrize(
    ("tag", "kind"),
    [
        ("spoiler", "spoiler"),
        ("spoiler.frieren", "spoiler"),
        ("nsfw", "nsfw"),
        ("nsfw.gore", "nsfw"),
        ("frieren", None),
        ("spoilerish", None),
        ("x.spoiler", None),
    ],
)
def test_tag_kind(tag: str, kind: str | None) -> None:
    assert tag_kind(tag) == kind


def test_concealing_tags_keeps_order() -> None:
    assert concealing_tags(["nsfw", "frieren", "spoiler.a"]) == ["nsfw", "spoiler.a"]


def test_series_titles() -> None:
    assert series_titles(["series.frieren", "series", "ask", "series.a.b"]) == ["frieren", "a.b"]


@pytest.mark.parametrize(
    ("post_tags", "comment_tags", "covered"),
    [
        (["spoiler.frieren"], ["spoiler.frieren"], True),
        (["spoiler.frieren"], ["frieren"], True),
        (["spoiler.frieren"], [], True),
        (["spoiler.frieren"], ["spoiler.oshi no ko"], False),
        (["spoiler.frieren"], ["spoiler.frieren.s2"], False),
        (["spoiler.frieren"], ["spoiler"], False),
        (["spoiler"], ["spoiler"], False),
        (["spoiler"], ["spoiler.frieren"], False),
        (["spoiler.spice and wolf", "spoiler.maoyuu"], ["spoiler.maoyuu"], True),
        (
            ["spoiler.spice and wolf", "spoiler.maoyuu"],
            ["spoiler.spice and wolf", "spoiler.maoyuu"],
            True,
        ),
        (
            ["spoiler.spice and wolf", "spoiler.maoyuu"],
            ["spoiler.maoyuu", "spoiler.frieren"],
            False,
        ),
        (["nsfw"], ["nsfw"], True),
        (["spoiler.frieren"], ["nsfw"], False),
        ([], ["spoiler.frieren"], False),
    ],
)
def test_covers(post_tags: list[str], comment_tags: list[str], covered: bool) -> None:
    assert covers(post_tags, comment_tags) is covered


@pytest.mark.parametrize(
    ("tags", "label"),
    [
        (["spoiler"], "Spoiler"),
        (["spoiler.frieren"], "Spoiler: frieren"),
        (["spoiler", "spoiler.frieren"], "Spoiler: frieren + general"),
        (["spoiler.frieren", "spoiler"], "Spoiler: frieren + general"),
        (["nsfw.gore", "nsfw", "spoiler"], "Spoiler · NSFW: gore + general"),
        (["spoiler.spice and wolf", "spoiler.maoyuu"], "Spoiler: spice and wolf, maoyuu"),
        (["nsfw"], "NSFW"),
        (["nsfw", "spoiler.frieren"], "Spoiler: frieren · NSFW"),
        (["nsfw.gore"], "NSFW: gore"),
        (["spoiler.frieren.s2"], "Spoiler: frieren.s2"),
    ],
)
def test_gate_label(tags: list[str], label: str) -> None:
    assert gate_label(tags) == label
