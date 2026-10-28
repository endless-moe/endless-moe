import pytest

from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT, validate_tags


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
