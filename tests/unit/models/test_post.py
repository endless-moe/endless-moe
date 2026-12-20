from datetime import UTC, datetime

import pytest
from sqlalchemy import DateTime, Table, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from endless_moe.models import Base, Group, Post
from endless_moe.models.base import REASON_MAX_LENGTH
from endless_moe.models.post import (
    DISTINGUISHED_AS_LABELS,
    LINK_MAX_LENGTH,
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    DistinguishedAs,
    validate_link,
    validate_text,
    validate_title,
)
from endless_moe.models.tags import TAGS_MAX_COUNT
from endless_moe.models.viewer import Viewer

AT = datetime(2026, 11, 18, tzinfo=UTC)


def _posts() -> Table:
    return Base.metadata.tables["posts"]


def _ddl(element: object) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(element.compile(dialect=dialect))  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "title", ["x", "My Little Pony: Friendship is Magic", "a" * TITLE_MAX_LENGTH, "呪術廻戦"]
)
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


def test_url_path_includes_title_slug() -> None:
    post = Post(slug="abc123", title="Hello, World!", group=Group(path="anime.episodes"))

    assert post.url_path == "/~anime.episodes/abc123/hello_world"


def test_url_path_deleted() -> None:
    post = Post(
        slug="abc12",
        title="NGNL season 2",
        deleted_at=datetime(2026, 10, 1, tzinfo=UTC),
        group=Group(path="anime"),
    )

    assert post.url_path == "/~anime/abc12"


def test_url_path_removed_has_no_title_slug() -> None:
    post = Post(slug="abc12", title="NGNL season 2", removed_at=AT, group=Group(path="anime"))

    assert post.url_path == "/~anime/abc12"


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


@pytest.mark.parametrize(
    ("excerpt", "cut"), [(None, False), ("whole text", False), ("cut short…", True)]
)
def test_excerpt_cut(excerpt: str | None, cut: bool) -> None:
    assert Post(excerpt=excerpt).excerpt_cut is cut


def test_markdown_id_prefix() -> None:
    assert Post(slug="abc12").markdown_id_prefix == "post-abc12"


def test_slug_length() -> None:
    assert Post.slug_length == 5


def test_relationships_never_lazy_load() -> None:
    # async sessions can't lazy-load; a missing eager load must fail loudly
    relationships = Post.__mapper__.relationships
    assert relationships["group"].lazy == "raise"
    assert relationships["user"].lazy == "raise"
    assert relationships["removed_by"].lazy == "raise"
    assert [c.name for c in relationships["user"].local_columns] == ["user_id"]
    assert [c.name for c in relationships["removed_by"].local_columns] == ["removed_by_id"]


def test_checks_in_db() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "ck_posts_title_not_blank" in ddl
    assert (
        "CONSTRAINT ck_posts_content_until_deleted"
        " CHECK (title IS NOT NULL OR deleted_at IS NOT NULL)" in ddl
    )
    assert f"length(text) <= {TEXT_MAX_LENGTH}" in ddl
    assert f"cardinality(tags) <= {TAGS_MAX_COUNT}" in ddl
    assert "ON DELETE RESTRICT" in ddl


def test_column_types() -> None:
    columns = _posts().c
    assert columns.title.nullable
    assert isinstance(columns.deleted_at.type, DateTime)
    assert columns.deleted_at.type.timezone
    assert columns.deleted_at.nullable
    assert columns.title.type.length == TITLE_MAX_LENGTH  # type: ignore[attr-defined]
    assert columns.link.type.length == LINK_MAX_LENGTH  # type: ignore[attr-defined]
    assert columns.link.nullable
    assert columns.text.nullable
    assert isinstance(columns.text_html.type, Text)
    assert columns.text_html.nullable
    assert isinstance(columns.excerpt.type, Text)
    assert columns.excerpt.nullable
    assert not columns.tags.nullable
    assert columns.tags.server_default is not None


@pytest.mark.parametrize(
    ("name", "columns"),
    [
        ("ix_posts_created_at_id", "(created_at DESC, id DESC)"),
        ("ix_posts_group_id_created_at_id", "(group_id, created_at DESC, id DESC)"),
        ("ix_posts_user_id", "(user_id)"),
        ("ix_posts_last_activity_at_id", "(last_activity_at DESC, id DESC)"),
        (
            "ix_posts_group_id_last_activity_at_id",
            "(group_id, last_activity_at DESC, id DESC)",
        ),
        ("ix_posts_comment_count_id", "(comment_count DESC, id DESC)"),
        ("ix_posts_group_id_comment_count_id", "(group_id, comment_count DESC, id DESC)"),
    ],
)
def test_listing_indexes(name: str, columns: str) -> None:
    index = next(i for i in _posts().indexes if i.name == name)

    assert columns in _ddl(CreateIndex(index))


def test_tags_gin_index() -> None:
    index = next(i for i in _posts().indexes if i.name == "ix_posts_tags")

    assert "USING gin (tags)" in _ddl(CreateIndex(index))


def test_tag_lock_columns() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "pinned_tags VARCHAR[] DEFAULT '{}' NOT NULL" in ddl
    assert "barred_tags VARCHAR[] DEFAULT '{}' NOT NULL" in ddl


def test_removal_columns() -> None:
    columns = _posts().c
    assert isinstance(columns.removed_at.type, DateTime)
    assert columns.removed_at.type.timezone
    assert columns.removed_at.nullable
    assert columns.removed_by_id.nullable
    assert columns.removal_reason.nullable
    assert columns.removal_reason.type.length == REASON_MAX_LENGTH  # type: ignore[attr-defined]
    assert isinstance(columns.locked_at.type, DateTime)
    assert columns.locked_at.type.timezone
    assert columns.locked_at.nullable
    (key,) = columns.removed_by_id.foreign_keys
    assert key.target_fullname == "users.id"
    assert key.ondelete == "RESTRICT"


def test_removal_checks_in_db() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert (
        "CONSTRAINT ck_posts_removed_by_with_removed_at"
        " CHECK ((removed_at IS NULL) = (removed_by_id IS NULL))" in ddl
    )
    assert (
        "CONSTRAINT ck_posts_removal_reason_needs_removal"
        " CHECK (removal_reason IS NULL OR removed_at IS NOT NULL)" in ddl
    )


def test_admin_deleted_column() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "admin_deleted BOOLEAN DEFAULT false NOT NULL" in ddl
    assert (
        "CONSTRAINT ck_posts_admin_deleted_needs_deleted"
        " CHECK (NOT admin_deleted OR deleted_at IS NOT NULL)" in ddl
    )


def test_distinguished_as_values() -> None:
    assert [value.value for value in DistinguishedAs] == ["moderator", "admin"]
    assert DISTINGUISHED_AS_LABELS == {
        DistinguishedAs.MODERATOR: "Moderator",
        DistinguishedAs.ADMIN: "Admin",
    }


def test_distinguished_as_column() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "distinguished_as VARCHAR," in ddl
    assert "distinguished_as IN" not in ddl


AUTHOR_ID = 7
VIEWERS = [
    "logged_out",
    "member",
    "author",
    "matching_remove_grant",
    "other_remove_grant",
    "lock_grants",
    "all_grant",
    "admin",
]
_VIEWER_GRANTS = {
    "matching_remove_grant": ["post.remove"],
    "other_remove_grant": ["comment.remove"],
    "lock_grants": ["post.lock", "comment.lock"],
    "all_grant": ["all"],
}


def _viewer(name: str) -> Viewer | None:
    if name == "logged_out":
        return None
    return Viewer(
        id=AUTHOR_ID if name == "author" else 8,
        username="Viewer",
        is_admin=name == "admin",
        grants=frozenset(_VIEWER_GRANTS.get(name, [])),
        ban=None,
    )


def _post(*, removed: bool = False, deleted: bool = False, purged: bool = False) -> Post:
    return Post(
        user_id=AUTHOR_ID,
        title=None if purged else "x",
        deleted_at=AT if deleted or purged else None,
        removed_at=AT if removed else None,
        removed_by_id=9 if removed else None,
    )


@pytest.mark.parametrize("viewer", VIEWERS)
def test_visible_to_live(viewer: str) -> None:
    assert _post().visible_to(_viewer(viewer))


@pytest.mark.parametrize("viewer", VIEWERS)
def test_visible_to_removed(viewer: str) -> None:
    expected = viewer in {"author", "matching_remove_grant", "all_grant", "admin"}

    assert _post(removed=True).visible_to(_viewer(viewer)) is expected


@pytest.mark.parametrize("viewer", VIEWERS)
def test_visible_to_deleted(viewer: str) -> None:
    assert _post(deleted=True).visible_to(_viewer(viewer)) is (viewer == "admin")


@pytest.mark.parametrize("viewer", VIEWERS)
def test_visible_to_removed_and_deleted(viewer: str) -> None:
    post = _post(removed=True, deleted=True)

    assert post.visible_to(_viewer(viewer)) is (viewer == "admin")


@pytest.mark.parametrize("viewer", VIEWERS)
def test_visible_to_purged(viewer: str) -> None:
    assert _post(purged=True).visible_to(_viewer(viewer)) is False


def test_sort_columns() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "last_activity_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "comment_count INTEGER DEFAULT '0' NOT NULL" in ddl


TAGS = ["spoiler.frieren", "nsfw", "anime"]


def _member(name: str) -> Viewer:
    viewer = _viewer(name)
    assert viewer is not None
    return viewer


def test_entry_gate_tags_visible() -> None:
    post = _post()
    post.tags = TAGS

    assert post.entry_gate_tags(_member("member")) == TAGS


def test_entry_gate_tags_author() -> None:
    post = _post(removed=True)
    post.tags = TAGS

    assert post.entry_gate_tags(_member("author")) == []


def test_entry_gate_tags_hidden() -> None:
    post = _post(removed=True)
    post.tags = TAGS

    # the post page hides a hidden post's sub-tags
    assert post.entry_gate_tags(_member("member")) == ["nsfw", "spoiler"]
