from types import SimpleNamespace

import pytest

from endless_moe.models.viewer import Viewer
from endless_moe.templating import templates
from tests.unit.builders import make_viewer


def _tag_list(tags: list[str]) -> str:
    template = templates.env.from_string(
        '{% from "macros/tags.html" import tag_list %}{{ tag_list(tags) }}'
    )
    return template.render(tags=tags)


def _concealed(tags: list[str], viewer: Viewer | None, author_id: int) -> str:
    request = SimpleNamespace(state=SimpleNamespace(viewer=viewer))
    template = templates.env.from_string(
        '{% from "macros/tags.html" import concealed with context %}'
        "{% call concealed(tags, author_id) %}<p>body</p>{% endcall %}"
    )
    return template.render(tags=tags, author_id=author_id, request=request)


def test_tag_list_classes() -> None:
    html = _tag_list(["spoiler.a", "nsfw", "frieren"])

    assert '<ul class="post-tags">' in html
    assert '<li class="tag-spoiler">spoiler.a</li>' in html
    assert '<li class="tag-nsfw">nsfw</li>' in html
    assert "<li>frieren</li>" in html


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
