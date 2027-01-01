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
    validate_domain,
    validate_link,
    validate_text,
    validate_title,
)
from endless_moe.models.tags import TAGS_MAX_COUNT
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from tests.unit.builders import make_post, make_user, make_viewer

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
        # the port isn't part of the host
        (
            f"https://{'a.' * 125}com:8080/",
            f"https://{'a.' * 125}com:8080/",
        ),
    ],
)
def test_validate_link_returns_canonical_form(link: str, canonical: str) -> None:
    assert validate_link(link) == canonical


@pytest.mark.parametrize(
    "link",
    [
        # normalize_link turns "javascript:alert(1)" into this
        "https://javascript:alert(1)",
        "https://data:text/html,<script>",
        "https://",
        "https://example.com:99999",
        "https://[::1",
        "https://exa mple.com",
        "https://example.com/" + "a" * LINK_MAX_LENGTH,
        # only over the limit after percent-encoding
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


@pytest.mark.parametrize("host", ["a" * 250 + ".com", "a." * 125 + "info"])
def test_validate_link_rejects_long_host(host: str) -> None:
    with pytest.raises(ValueError, match="domain in a link may not exceed 253"):
        validate_link(f"https://{host}/")


@pytest.mark.parametrize(
    ("value", "domain"),
    [
        ("example.com", "example.com"),
        (" WWW.Example.com ", "example.com"),
        ("blog.example.com", "blog.example.com"),
        ("xn--wgv71a.jp", "xn--wgv71a.jp"),
        ("2001:db8::1", "2001:db8::1"),
        ("localhost", "localhost"),
        ("www.com", "www.com"),
        ("www.", "www"),
        ("www.www.example.com", "example.com"),
        ("www.www.com", "www.com"),
        ("example.com.", "example.com"),
        ("www.example.com..", "example.com"),
        (".", "."),
    ],
)
def test_validate_domain(value: str, domain: str) -> None:
    assert validate_domain(value) == domain
    # links on the site contain the result, which is checked again when they're opened
    assert validate_domain(domain) == domain


@pytest.mark.parametrize(
    "value",
    [
        "",
        "  ",
        "a b.com",
        "a\x00.com",
        "a/b",
        "a\\b",
        "a?b",
        "a#b",
        "u@a.com",
        "[::1]",
        "a" * (LINK_MAX_LENGTH + 1),
    ],
)
def test_validate_domain_refused(value: str) -> None:
    with pytest.raises(ValueError):
        validate_domain(value)


@pytest.mark.parametrize("text", ["x", "line one\nline two\n\ttabbed", "a" * TEXT_MAX_LENGTH])
def test_validate_text_accepts(text: str) -> None:
    validate_text(text)


@pytest.mark.parametrize("text", ["a" * (TEXT_MAX_LENGTH + 1), "nul\x00byte", "cr\rreturn"])
def test_validate_text_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        validate_text(text)


@pytest.mark.parametrize(
    ("title", "removed_at", "deleted_at", "path"),
    [
        ("Hello, World!", None, None, "/~anime.episodes/abc12/hello_world"),
        ("?!", None, None, "/~anime.episodes/abc12"),
        ("NGNL season 2", None, AT, "/~anime.episodes/abc12"),
        ("NGNL season 2", AT, None, "/~anime.episodes/abc12"),
    ],
    ids=["title slug", "title without a slug", "deleted", "removed"],
)
def test_url_path(
    title: str, removed_at: datetime | None, deleted_at: datetime | None, path: str
) -> None:
    post = make_post(
        slug="abc12",
        title=title,
        removed_at=removed_at,
        deleted_at=deleted_at,
        group=Group(path="anime.episodes"),
    )

    assert post.url_path == path


@pytest.mark.parametrize(
    ("link", "domain"),
    [
        ("https://www.example.com/x", "example.com"),
        ("https://news.example.com", "news.example.com"),
        ("https://EXAMPLE.com:8080/x", "example.com"),
        # validate_link stores internationalized hosts as punycode
        ("https://www.xn--r8jz45g.jp/x", "xn--r8jz45g.jp"),
        ("https://www.com/", "www.com"),
        ("https://www./", "www"),
        ("https://www.www.example.com/x", "example.com"),
        ("https://example.com./x", "example.com"),
        (None, None),
    ],
)
def test_link_domain(link: str | None, domain: str | None) -> None:
    assert make_post(link=link).link_domain == domain


@pytest.mark.parametrize(
    ("excerpt", "cut"), [(None, False), ("whole text", False), ("cut short…", True)]
)
def test_excerpt_cut(excerpt: str | None, cut: bool) -> None:
    assert make_post(excerpt=excerpt).excerpt_cut is cut


def test_markdown_id_prefix() -> None:
    assert make_post(slug="abc12").markdown_id_prefix == "post-abc12"


def test_slug_length() -> None:
    assert Post.slug_length == 5


def test_relationships_never_lazy_load() -> None:
    # async sessions can't lazy-load. with "raise", a query that forgot to load one fails clearly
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
        ("ix_posts_vote_count_id", "(vote_count DESC, id DESC)"),
        ("ix_posts_group_id_vote_count_id", "(group_id, vote_count DESC, id DESC)"),
    ],
)
def test_listing_indexes(name: str, columns: str) -> None:
    index = next(i for i in _posts().indexes if i.name == name)

    assert columns in _ddl(CreateIndex(index))


def test_tags_gin_index() -> None:
    index = next(i for i in _posts().indexes if i.name == "ix_posts_tags")

    assert "USING gin (tags)" in _ddl(CreateIndex(index))


@pytest.mark.parametrize(
    ("name", "expression"),
    [
        ("ix_posts_tag_paths", "tag_paths(tags)"),
        ("ix_posts_link_domain_path", "domain_path(link_host(link))"),
    ],
)
def test_filter_gist_indexes(name: str, expression: str) -> None:
    index = next(i for i in _posts().indexes if i.name == name)

    assert f"USING gist ({expression})" in _ddl(CreateIndex(index))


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
VIEWERS = {
    "logged_out": None,
    "member": make_viewer(id=8),
    "author": make_viewer(id=AUTHOR_ID),
    "matching_remove_grant": make_viewer(Grant.POST_REMOVE, id=8),
    "other_remove_grant": make_viewer(Grant.COMMENT_REMOVE, id=8),
    "lock_grants": make_viewer(Grant.POST_LOCK, Grant.COMMENT_LOCK, id=8),
    "all_grant": make_viewer(Grant.ALL, id=8),
    "admin": make_viewer(id=8, is_admin=True),
}


@pytest.mark.parametrize("viewer", VIEWERS)
@pytest.mark.parametrize(
    ("title", "removed_at", "deleted_at", "seen_by"),
    [
        ("x", None, None, set(VIEWERS)),
        ("x", AT, None, {"author", "matching_remove_grant", "all_grant", "admin"}),
        ("x", None, AT, {"admin"}),
        ("x", AT, AT, {"admin"}),
        (None, None, AT, set()),
    ],
    ids=["live", "removed", "deleted", "removed and deleted", "purged"],
)
def test_visible_to(
    title: str | None,
    removed_at: datetime | None,
    deleted_at: datetime | None,
    seen_by: set[str],
    viewer: str,
) -> None:
    post = make_post(
        user=make_user(id=AUTHOR_ID), title=title, removed_at=removed_at, deleted_at=deleted_at
    )

    assert post.visible_to(VIEWERS[viewer]) is (viewer in seen_by)


def test_sort_columns() -> None:
    ddl = _ddl(CreateTable(_posts()))
    assert "last_activity_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "comment_count INTEGER DEFAULT '0' NOT NULL" in ddl


@pytest.mark.parametrize(
    ("viewer", "removed_at", "gate_tags"),
    [
        (make_viewer(id=8), None, ["spoiler.frieren", "nsfw", "anime"]),
        (make_viewer(id=AUTHOR_ID), AT, []),
        # the sub-tags of a hidden post are hidden too
        (make_viewer(id=8), AT, ["nsfw", "spoiler"]),
    ],
    ids=["visible", "author", "hidden"],
)
def test_entry_gate_tags(viewer: Viewer, removed_at: datetime | None, gate_tags: list[str]) -> None:
    post = make_post(
        user=make_user(id=AUTHOR_ID),
        tags=["spoiler.frieren", "nsfw", "anime"],
        removed_at=removed_at,
    )

    assert post.entry_gate_tags(viewer) == gate_tags
