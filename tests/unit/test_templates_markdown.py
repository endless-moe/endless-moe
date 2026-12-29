from endless_moe.templating import templates


def _field(**overrides: object) -> str:
    args: dict[str, object] = {
        "id": "t",
        "error_id": "t-err",
        "label": "Comment",
        "value": "",
        "error": None,
        "maxlength": 50000,
        "rows": 5,
        "required": True,
        "preview_html": "",
    } | overrides
    template = templates.env.from_string(
        '{% from "macros/markdown.html" import markdown_field %}{{ markdown_field(**args) }}'
    )
    return template.render(args=args)


def test_markdown_field_attrs() -> None:
    html = _field()

    for attribute in [
        'id="t"',
        'name="text"',
        'rows="5"',
        "required",
        'maxlength="50000"',
        'hx-post="/preview/markdown"',
        'hx-trigger="input changed delay:500ms"',
        'hx-sync="this:replace"',
        'hx-target="#t-preview-body"',
        'hx-swap="innerHTML"',
        'hx-status:4xx="swap:none"',
        'hx-status:5xx="swap:none"',
        'data-preview-status="t-preview-status"',
    ]:
        assert attribute in html
    assert '<label class="form-label" for="t">Comment</label>' in html
    assert (
        '<p class="markdown-preview-status" id="t-preview-status" aria-live="polite" hidden>'
        in html
    )
    assert "aria-invalid" not in html
    assert "form-error" not in html


def test_markdown_field_preview_on_open() -> None:
    html = _field(preview_on_open=True)

    assert (
        "hx-trigger=\"input changed delay:500ms, toggle[newState=='open'] from:'closest details'\""
        in html
    )


def test_markdown_field_optional_not_required() -> None:
    html = _field(required=False, optional=True, label="Text")

    assert 'for="t">Text <span class="form-optional">(optional)</span></label>' in html
    assert " required" not in html


def test_markdown_field_preview_html() -> None:
    html = _field(preview_html="<p>x</p>")

    assert '<div class="markdown-preview-body" id="t-preview-body" hx-ignore><p>x</p></div>' in html


def test_markdown_field_empty_preview() -> None:
    # the CSS hides the container with :empty, which even whitespace would break
    assert 'id="t-preview-body" hx-ignore></div>' in _field()


def test_markdown_field_value_escaped() -> None:
    html = _field(value="</textarea><b>")

    assert "&lt;/textarea&gt;&lt;b&gt;</textarea>" in html


def test_markdown_field_error() -> None:
    html = _field(error="Comments can't be blank.")

    assert 'aria-invalid="true" aria-describedby="t-err"' in html
    assert '<p class="form-error" id="t-err">Comments can&#39;t be blank.</p>' in html
