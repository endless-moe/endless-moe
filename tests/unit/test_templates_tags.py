from types import SimpleNamespace

import pytest

from endless_moe.models import Post
from endless_moe.models.listed_tag import TagList
from endless_moe.models.viewer import Viewer
from endless_moe.templating import templates
from tests.unit.builders import make_listed_tag, make_viewer


def _tag_list(tags: list[str], listed: TagList | None = None, post: Post | None = None) -> str:
    template = templates.env.from_string(
        '{% from "macros/tags.html" import tag_list %}{{ tag_list(tags, listed, post) }}'
    )
    return template.render(tags=tags, listed=listed, post=post)


def _concealed(tags: list[str], viewer: Viewer | None, author_id: int) -> str:
    request = SimpleNamespace(state=SimpleNamespace(viewer=viewer))
    template = templates.env.from_string(
        '{% from "macros/tags.html" import concealed with context %}'
        "{% call concealed(tags, author_id) %}<p>body</p>{% endcall %}"
    )
    return template.render(tags=tags, author_id=author_id, request=request)


def _tag_field(**overrides: object) -> str:
    args = {"prefix": "tags", "suffix": "post", "value": "", "error": None} | overrides
    template = templates.env.from_string(
        '{% from "macros/tags.html" import tag_field with context %}{{ tag_field(**args) }}'
    )
    return template.render(args=args, tags_max_count=10, tag_max_length=200)


def test_tag_list_classes() -> None:
    html = _tag_list(["spoiler.a", "nsfw", "ask"])

    assert '<ul class="post-tags">' in html
    assert '<li class="tag-spoiler">spoiler.a</li>' in html
    assert '<li class="tag-nsfw">nsfw</li>' in html
    assert "<li>ask</li>" in html


def test_tag_list_hues() -> None:
    listed = TagList(
        [
            make_listed_tag(path="ask", hue=255),
            make_listed_tag(path="humor", hue=0),
            make_listed_tag(path="series", any_subtag=True),
        ]
    )

    html = _tag_list(["ask.survey", "humor", "series.x", "spoiler.a"], listed)

    assert '<li class="tag-hue-255">ask.survey</li>' in html
    assert '<li class="tag-hue-0">humor</li>' in html
    assert "<li>series.x</li>" in html
    assert '<li class="tag-spoiler">spoiler.a</li>' in html


def test_tag_list_links(post: Post) -> None:
    listed = TagList([make_listed_tag(path="ask", hue=255)])

    html = _tag_list(["ask.survey", "spoiler.<b>&c"], listed, post)

    assert '<li class="tag-hue-255"><a href="/~anime?tag=ask.survey">ask.survey</a></li>' in html
    assert (
        '<li class="tag-spoiler"><a href="/~anime?tag=spoiler.%3Cb%3E%26c">'
        "spoiler.&lt;b&gt;&amp;c</a></li>"
    ) in html


def test_tag_list_empty_renders_nothing() -> None:
    assert _tag_list([]).strip() == ""


def test_concealed_wraps_for_logged_out() -> None:
    html = _concealed(["spoiler.frieren"], None, 1)

    assert '<details class="concealed">' in html
    assert '<span class="concealed-label">Spoiler: frieren</span>' in html
    assert '<span class="concealed-show">Show</span>' in html
    assert '<span class="concealed-hide">Hide</span>' in html
    assert html.index("<summary>") < html.index("<p>body</p>") < html.index("</details>")


def test_concealed_wraps_for_other_user() -> None:
    html = _concealed(["nsfw"], make_viewer(id=2), 1)

    assert '<details class="concealed concealed-nsfw">' in html
    assert '<span class="concealed-label">NSFW</span>' in html
    assert "<p>body</p>" in html


def test_concealed_spoiler_and_nsfw_not_nsfw_class() -> None:
    html = _concealed(["nsfw", "spoiler.frieren"], None, 1)

    assert '<details class="concealed">' in html
    assert '<span class="concealed-label">Spoiler: frieren · NSFW</span>' in html


@pytest.mark.parametrize(
    ("tags", "viewer"),
    [(["spoiler.frieren"], make_viewer(id=1)), (["frieren"], None)],
    ids=["author", "no concealing tags"],
)
def test_concealed_bare(tags: list[str], viewer: Viewer | None) -> None:
    html = _concealed(tags, viewer, 1)

    assert "<p>body</p>" in html
    assert "<details" not in html


def test_tag_label_escaped() -> None:
    assert '<li class="tag-spoiler">spoiler.&lt;b&gt;</li>' in _tag_list(["spoiler.<b>"])
    html = _concealed(["spoiler.<b>"], None, 1)
    assert "Spoiler: &lt;b&gt;" in html
    assert "<b>" not in html


def test_tag_field_plain() -> None:
    html = _tag_field(value="ask\n<b>")

    assert '<label class="form-label" for="tags-post">Tags <span class="form-optional">' in html
    assert '<tag-input data-kind="post">' in html
    assert '<textarea class="form-input" id="tags-post" name="tags" rows="4"' in html
    assert 'aria-describedby="tags-hint-post"' in html
    assert ">ask\n&lt;b&gt;</textarea>" in html
    assert "aria-invalid" not in html
    assert "tags-pinned" not in html
    assert "tags-error" not in html


def test_tag_field_all_parts() -> None:
    html = _tag_field(
        error="Bad <i>.",
        saved=["ask", "ama", 'series."><b>'],
        pinned=["ask", "ama"],
        titles=["frieren", "yes, no, or maybe?"],
    )

    assert (
        '<tag-input data-kind="post" data-saved="ask\nama\nseries.&#34;&gt;&lt;b&gt;"'
        ' data-pinned="ask\nama" data-titles="frieren\nyes, no, or maybe?">'
    ) in html
    assert (
        'aria-describedby="tags-hint-post tags-pinned-post tags-error-post" aria-invalid="true"'
    ) in html
    assert (
        '<p class="form-hint tag-hint-pinned" id="tags-pinned-post">'
        "Added by a moderator and can't be removed: ask, ama.</p>"
    ) in html
    assert '<p class="form-error" id="tags-error-post">Bad &lt;i&gt;.</p>' in html
    assert "<b>" not in html


def test_tag_field_empty_suffix() -> None:
    html = _tag_field(suffix="", error="Bad.")

    assert 'for="tags"' in html
    assert 'id="tags" name="tags"' in html
    assert 'aria-describedby="tags-hint tags-error"' in html
    assert 'id="tags-hint"' in html
    assert 'id="tags-error"' in html


@pytest.mark.parametrize(
    ("kind", "optional", "rows", "start", "end"),
    [
        ("post", True, 4, "", 'Use "." for sub-tags, e.g. <i>spoiler.frieren</i>.'),
        (
            "grant",
            False,
            4,
            "",
            "Added tags can't be removed by the author, and removed tags can't be added back by"
            " them.",
        ),
        (
            "comment",
            True,
            2,
            "Only spoiler and NSFW tags. ",
            'Use "." for sub-tags, e.g. <i>spoiler.spice and wolf</i>.',
        ),
    ],
)
def test_tag_field_kinds(kind: str, optional: bool, rows: int, start: str, end: str) -> None:
    html = _tag_field(kind=kind)

    assert f'<tag-input data-kind="{kind}">' in html
    assert ("(optional)" in html) is optional
    assert f'rows="{rows}"' in html
    assert (
        f'<p class="form-hint" id="tags-hint-post">{start}'
        '<span class="tag-hint-lines">One per line, up to</span>'
        '<span class="tag-hint-chips">Up to</span>'
        f" 10, each at most 200 characters. {end}</p>"
    ) in html
