import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.errors import NotAllowed
from endless_moe.models.listed_tag import TagList
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.tag_list import (
    DESCRIPTION_TOO_LONG,
    HUE_UNKNOWN,
    PATH_BLANK,
    ListedTagInvalid,
    ListedTagNotFound,
)
from tests.unit.builders import make_listed_tag, make_viewer
from tests.unit.routers.pages import ORIGIN, page_part

AT = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def editor(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with only the grant for the tag list."""
    return log_in(make_viewer(Grant.TAGS_MANAGE))


@pytest.fixture
def listed(tag_list_service: MagicMock) -> TagList:
    """Put a few tags on the page."""
    tag_list = TagList(
        [
            make_listed_tag(slug="askk", path="ask", description="A question", hue=240),
            make_listed_tag(slug="surv", path="ask.survey", mod_only=True),
            make_listed_tag(slug="deep", path="ask.survey.a.b.c", hue=0),
            make_listed_tag(slug="seri", path="series", any_subtag=True),
            make_listed_tag(slug="vide", path="video", retired_at=AT),
            make_listed_tag(slug="amvv", path="video.amv"),
        ]
    )
    tag_list_service.manage.return_value = tag_list
    return tag_list


def _row(text: str, slug: str) -> str:
    match = re.search(rf'<li class="[^"]+" id="tag-{slug}">.*?</li>', text, re.S)
    assert match is not None
    return match.group()


def _add_form(text: str) -> str:
    return page_part(text, '<form method="post" action="/mod/tags" novalidate>', "</form>")


def _checked(html: str) -> list[str]:
    """Return the ids of the checked radio buttons and checkboxes."""
    return re.findall(r'<input[^>]* id="([^"]+)"[^>]* checked>', html)


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/mod/tags"),
        ("post", "/mod/tags"),
        ("post", "/mod/tags/ab12"),
        ("post", "/mod/tags/ab12/retire"),
    ],
)
def test_logged_out(client: TestClient, tag_list_service: MagicMock, method: str, url: str) -> None:
    response = client.request(method, url)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    tag_list_service.manage.assert_not_awaited()
    tag_list_service.add.assert_not_awaited()
    tag_list_service.edit.assert_not_awaited()
    tag_list_service.set_retired.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "url", "operation", "error", "status"),
    [
        ("get", "/mod/tags", "manage", NotAllowed(), 403),
        ("post", "/mod/tags", "add", NotAllowed(), 403),
        ("post", "/mod/tags/nope", "edit", ListedTagNotFound("nope"), 404),
        ("post", "/mod/tags/nope/retire", "set_retired", ListedTagNotFound("nope"), 404),
    ],
)
def test_refused(
    client: TestClient,
    logged_in: Viewer,
    tag_list_service: MagicMock,
    method: str,
    url: str,
    operation: str,
    error: Exception,
    status: int,
) -> None:
    getattr(tag_list_service, operation).side_effect = error

    assert client.request(method, url).status_code == status


@pytest.mark.usefixtures("listed")
def test_page(client: TestClient, editor: Viewer, tag_list_service: MagicMock) -> None:
    response = client.get("/mod/tags")
    text = response.text

    assert response.status_code == 200
    assert "<title>Tags" in text
    assert '<a href="/mod/tags" aria-current="page">Tags</a>' in text
    assert "Retired tags can't be added to posts. Posts that already have one keep it." in text
    tag_list_service.manage.assert_awaited_once_with(editor)
    assert re.findall(r'<li class="report-reason-row (tag-row-\d)" id="tag-(\w+)">', text) == [
        ("tag-row-0", "askk"),
        ("tag-row-1", "surv"),
        ("tag-row-3", "deep"),
        ("tag-row-0", "seri"),
        ("tag-row-0", "vide"),
        ("tag-row-1", "amvv"),
    ]

    ask = _row(text, "askk")
    assert '<span class="tag-swatch tag-hue-240"></span>' in ask
    assert "Color from" not in ask
    assert '<form method="post" action="/mod/tags/askk" aria-label="ask" novalidate>' in ask
    assert 'value="A question" maxlength="200"' in ask
    assert '<label for="hue-askk-none">None</label>' in ask
    assert ask.count('type="radio"') == 21
    assert '<label class="visually-hidden" for="hue-askk-240">Hue 240</label>' in ask
    assert _checked(ask) == ["hue-askk-240"]
    assert 'action="/mod/tags/askk/retire"' in ask
    assert "Retired" not in ask

    survey = _row(text, "surv")
    assert '<span class="tag-swatch tag-hue-240"></span>' in survey
    assert '<p class="form-hint">Color from ask</p>' in survey
    assert '<label for="hue-surv-none">Same as parent</label>' in survey
    assert _checked(survey) == ["hue-surv-none", "mod_only-surv"]

    deep = _row(text, "deep")
    assert '<span class="tag-swatch tag-hue-0"></span>' in deep
    assert "Color from" not in deep
    assert _checked(deep) == ["hue-deep-0"]

    series = _row(text, "seri")
    assert '<span class="tag-swatch' not in series
    assert _checked(series) == ["hue-seri-none", "any_subtag-seri"]

    video = _row(text, "vide")
    assert '<p class="retired-label">Retired</p>' in video
    assert 'action="/mod/tags/vide/restore"' in video
    assert "/retire" not in video

    amv = _row(text, "amvv")
    assert '<p class="retired-label">Retired with video</p>' in amv
    assert '<p class="retired-label">Retired</p>' not in amv
    assert 'action="/mod/tags/amvv/retire"' in amv

    add = _add_form(text)
    assert 'name="path" type="text" value=""' in add
    assert _checked(add) == ["hue-new-none"]
    assert "form-error" not in text
    ids = re.findall(r'\bid="([^"]+)"', text)
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize(
    ("data", "fields"),
    [
        (
            {},
            {"path": "", "description": "", "hue": None, "any_subtag": False, "mod_only": False},
        ),
        (
            {
                "path": "Ask.Foo",
                "description": "Foo",
                "hue": "0",
                "any_subtag": "1",
                "mod_only": "1",
            },
            {
                "path": "Ask.Foo",
                "description": "Foo",
                "hue": 0,
                "any_subtag": True,
                "mod_only": True,
            },
        ),
    ],
    ids=["empty", "filled"],
)
def test_add(
    client: TestClient,
    editor: Viewer,
    tag_list_service: MagicMock,
    data: dict[str, str],
    fields: dict[str, Any],
) -> None:
    response = client.post("/mod/tags", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/tags"
    tag_list_service.add.assert_awaited_once_with(actor=editor, **fields, origin=ORIGIN)


@pytest.mark.usefixtures("editor", "listed")
def test_add_invalid(client: TestClient, tag_list_service: MagicMock) -> None:
    tag_list_service.add.side_effect = ListedTagInvalid(
        {"path": " ", "description": "Kept", "hue": 75, "any_subtag": True, "mod_only": True},
        {"path": PATH_BLANK},
    )

    response = client.post("/mod/tags", data={"path": " "})
    text = response.text

    assert response.status_code == 422
    add = _add_form(text)
    assert 'name="path" type="text" value=" "' in add
    assert 'aria-describedby="path-hint-new path-error-new" aria-invalid="true">' in add
    assert '<p class="form-error" id="path-error-new">Enter a tag.</p>' in add
    assert 'value="Kept"' in add
    assert _checked(add) == ["hue-new-75", "any_subtag-new", "mod_only-new"]
    # the rows keep their stored values
    assert _checked(_row(text, "askk")) == ["hue-askk-240"]
    assert text.count('class="form-error"') == 1


def test_edit(client: TestClient, editor: Viewer, tag_list_service: MagicMock) -> None:
    response = client.post(
        "/mod/tags/ab12", data={"description": "Foo", "hue": "255", "mod_only": "1"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/tags"
    tag_list_service.edit.assert_awaited_once_with(
        actor=editor,
        slug="ab12",
        description="Foo",
        hue=255,
        any_subtag=False,
        mod_only=True,
        origin=ORIGIN,
    )


@pytest.mark.usefixtures("editor", "listed")
def test_edit_invalid(client: TestClient, tag_list_service: MagicMock) -> None:
    tag_list_service.edit.side_effect = ListedTagInvalid(
        {"description": "Refused", "hue": 30, "any_subtag": True, "mod_only": False},
        {"description": DESCRIPTION_TOO_LONG, "hue": HUE_UNKNOWN},
    )

    response = client.post("/mod/tags/SURV", data={"description": "Refused", "hue": "30"})
    text = response.text

    assert response.status_code == 422
    assert '<a href="/mod/tags" aria-current="page">Tags</a>' in text
    refused = _row(text, "surv")
    assert 'value="Refused"' in refused
    assert 'aria-invalid="true" aria-describedby="description-error-surv">' in refused
    assert f'id="description-error-surv">{DESCRIPTION_TOO_LONG}</p>' in refused
    assert '<fieldset class="form-group form-choice" aria-describedby="hue-error-surv">' in refused
    assert f'<p class="form-error" id="hue-error-surv">{HUE_UNKNOWN}</p>' in refused
    assert _checked(refused) == ["any_subtag-surv"]
    # the other forms stay as they were
    assert text.count('class="form-error"') == 2
    assert _checked(_add_form(text)) == ["hue-new-none"]


@pytest.mark.usefixtures("editor")
@pytest.mark.parametrize("url", ["/mod/tags", "/mod/tags/ab12"])
@pytest.mark.parametrize("hue", ["red", "7.5"])
def test_hue_not_number(
    client: TestClient, tag_list_service: MagicMock, url: str, hue: str
) -> None:
    assert client.post(url, data={"path": "x", "hue": hue}).status_code == 422
    tag_list_service.add.assert_not_awaited()
    tag_list_service.edit.assert_not_awaited()


@pytest.mark.parametrize(("change", "retired"), [("retire", True), ("restore", False)])
def test_change(
    client: TestClient, editor: Viewer, tag_list_service: MagicMock, change: str, retired: bool
) -> None:
    response = client.post(f"/mod/tags/ab12/{change}")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/tags"
    tag_list_service.set_retired.assert_awaited_once_with(
        actor=editor, slug="ab12", retired=retired, origin=ORIGIN
    )


@pytest.mark.usefixtures("editor")
@pytest.mark.parametrize("change", ["RETIRE", "delete"])
def test_change_unknown(client: TestClient, tag_list_service: MagicMock, change: str) -> None:
    assert client.post(f"/mod/tags/ab12/{change}").status_code == 404
    tag_list_service.set_retired.assert_not_awaited()
