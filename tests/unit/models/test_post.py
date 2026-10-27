import pytest
from sqlalchemy import Table, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from endless_moe.models import Base, Group, Post
from endless_moe.models.post import (
    LINK_MAX_LENGTH,
    TAG_MAX_LENGTH,
    TAGS_MAX_COUNT,
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    validate_link,
    validate_tags,
    validate_text,
    validate_title,
)


def _posts() -> Table:
    return Base.metadata.tables["posts"]


def _ddl(element: object) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(element.compile(dialect=dialect))  # type: ignore[attr-defined]


@pytest.mark.parametrize("title", ["x", "Frieren season 2", "a" * TITLE_MAX_LENGTH, "呪術廻戦"])
def test_validate_title_accepts(title: str) -> None:
    validate_title(title)


@pytest.mark.parametrize(
    "title", ["", "   ", "a" * (TITLE_MAX_LENGTH + 1), "line\nbreak", "nul\x00byte", "bell\x07"]
)
def test_validate_title_rejects(title: str) -> None:
    with pytest.raises(ValueError):
        validate_title(title)


@pytest.mark.parametrize(
    ("link", "canonical"),
    [
        ("https://example.com", "https://example.com/"),
        ("http://example.com/path?q=1#frag", "http://example.com/path?q=1#frag"),
        ("https://example.com:8080/x", "https://example.com:8080/x"),
        ("HTTPS://Example.COM/Path", "https://example.com/Path"),
        ("https://例え.jp/パス", "https://xn--r8jz45g.jp/%E3%83%91%E3%82%B9"),
        ("https://example.com/a b", "https://example.com/a%20b"),
        ("https://example.com/\x00", "https://example.com/"),
        ("https://example.com/a\x01b", "https://example.com/a%01b"),
        ("https:////example.com", "https://example.com/"),
        ("https:///path", "https://path/"),
        (
            "https://example.com/" + "a" * (LINK_MAX_LENGTH - 20),
            "https://example.com/" + "a" * (LINK_MAX_LENGTH - 20),
        ),
    ],
)
def test_validate_link_returns_canonical_form(link: str, canonical: str) -> None:
    assert validate_link(link) == canonical


@pytest.mark.parametrize(
    "link",
    [
        # forms normalize_link produces from scheme tricks: "javascript:alert(1)" etc.
        "https://javascript:alert(1)",
        "https://data:text/html,<script>",
        "https://",
        "https://example.com:99999",
        "https://[::1",
        "https://exa mple.com",
        "https://example.com/" + "a" * LINK_MAX_LENGTH,
        # under the limit as typed, over it once percent-encoded
        "https://example.com/" + "あ" * (LINK_MAX_LENGTH // 3),
    ],
)
def test_validate_link_rejects(link: str) -> None:
    with pytest.raises(ValueError):
        validate_link(link)


@pytest.mark.parametrize("link", ["javascript:alert(1)", "ftp://example.com/file"])
def test_validate_link_rejects_scheme(link: str) -> None:
    with pytest.raises(ValueError, match="http or https"):
        validate_link(link)


@pytest.mark.parametrize("text", ["x", "line one\nline two\n\ttabbed", "a" * TEXT_MAX_LENGTH])
def test_validate_text_accepts(text: str) -> None:
    validate_text(text)


@pytest.mark.parametrize("text", ["a" * (TEXT_MAX_LENGTH + 1), "nul\x00byte", "cr\rreturn"])
def test_validate_text_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        validate_text(text)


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
def test_validate_tags_accepts(tags: list[str]) -> None:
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
def test_validate_tags_rejects(tags: list[str]) -> None:
    with pytest.raises(ValueError):
        validate_tags(tags)


def test_validate_tags_names_offending_tag() -> None:
    with pytest.raises(ValueError, match=r'"a\.\.b"'):
        validate_tags(["fine", "a..b"])


def test_url_path_includes_title_slug() -> None:
    post = Post(slug="abc123", title="Hello, World!", group=Group(path="anime.episodes"))

    assert post.url_path == "/~anime.episodes/abc123/hello_world"


def test_url_path_without_title_slug() -> None:
    post = Post(slug="abc123", title="?!", group=Group(path="anime"))

    assert post.url_path == "/~anime/abc123"


@pytest.mark.parametrize(
    ("link", "domain"),
    [
        ("https://www.example.com/x", "example.com"),
        ("https://news.example.com", "news.example.com"),
        ("https://EXAMPLE.com:8080/x", "example.com"),
        # validate_link stores internationalized hosts as punycode; shown as stored
        ("https://www.xn--r8jz45g.jp/x", "xn--r8jz45g.jp"),
        (None, None),
    ],
)
def test_link_domain(link: str | None, domain: str | None) -> None:
    assert Post(link=link).link_domain == domain


def test_markdown_id_prefix() -> None:
    assert Post(slug="abc12").markdown_id_prefix == "post-abc12"


def test_slug_length() -> None:
    assert Post.slug_length == 5


def test_relationships_never_lazy_load() -> None:
    # async sessions can't lazy-load; a missing eager load must fail loudly
    relationships = Post.__mapper__.relationships
    assert relationships["group"].lazy == "raise"
    assert relationships["user"].lazy == "raise"


def test_checks_in_db() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "ck_posts_title_not_blank" in ddl
    assert f"length(text) <= {TEXT_MAX_LENGTH}" in ddl
    assert f"cardinality(tags) <= {TAGS_MAX_COUNT}" in ddl
    assert "ON DELETE RESTRICT" in ddl


def test_column_types() -> None:
    columns = _posts().c
    assert columns.title.type.length == TITLE_MAX_LENGTH  # type: ignore[attr-defined]
    assert columns.link.type.length == LINK_MAX_LENGTH  # type: ignore[attr-defined]
    assert columns.link.nullable
    assert columns.text.nullable
    assert isinstance(columns.text_html.type, Text)
    assert columns.text_html.nullable
    assert not columns.tags.nullable
    assert columns.tags.server_default is not None


@pytest.mark.parametrize(
    ("name", "columns"),
    [
        ("ix_posts_created_at_id", "(created_at DESC, id DESC)"),
        ("ix_posts_group_id_created_at_id", "(group_id, created_at DESC, id DESC)"),
        ("ix_posts_user_id", "(user_id)"),
    ],
)
def test_listing_indexes(name: str, columns: str) -> None:
    index = next(i for i in _posts().indexes if i.name == name)

    assert columns in _ddl(CreateIndex(index))


def test_tags_gin_index() -> None:
    index = next(i for i in _posts().indexes if i.name == "ix_posts_tags")

    assert "USING gin (tags)" in _ddl(CreateIndex(index))
