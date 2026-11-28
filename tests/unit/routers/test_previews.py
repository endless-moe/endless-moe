from datetime import timedelta
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from endless_moe.data.rate_limits import RateLimited
from endless_moe.models.viewer import Viewer
from endless_moe.services.previews import PreviewInvalid


def test_preview_logged_out(client: TestClient, preview_service: MagicMock) -> None:
    response = client.post("/preview/markdown", data={"text": "**b**"})

    assert response.status_code == 401
    assert response.text == ""
    preview_service.preview_markdown.assert_not_awaited()


def test_preview(client: TestClient, preview_service: MagicMock, logged_in: Viewer) -> None:
    response = client.post("/preview/markdown", data={"text": "**b**"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == "<p><strong>b</strong></p>\n"
    preview_service.preview_markdown.assert_awaited_once_with(viewer=logged_in, text="**b**")


def test_preview_ignores_other_fields(
    client: TestClient, preview_service: MagicMock, logged_in: Viewer
) -> None:
    # htmx sends the whole form the textarea is in
    client.post(
        "/preview/markdown", data={"text": "x", "tags": "a", "title": "T", "parent": "abc123"}
    )

    preview_service.preview_markdown.assert_awaited_once_with(viewer=logged_in, text="x")


def test_preview_blank(client: TestClient, preview_service: MagicMock, logged_in: Viewer) -> None:
    preview_service.preview_markdown.return_value = ""

    response = client.post("/preview/markdown", data={})

    assert response.status_code == 200
    assert response.text == ""
    preview_service.preview_markdown.assert_awaited_once_with(viewer=logged_in, text="")


def test_preview_too_long(
    client: TestClient, preview_service: MagicMock, logged_in: Viewer
) -> None:
    preview_service.preview_markdown.side_effect = PreviewInvalid(
        "Text may not exceed 50000 characters."
    )

    response = client.post("/preview/markdown", data={"text": "x"})

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "Text may not exceed 50000 characters."


def test_preview_rate_limited(
    client: TestClient, preview_service: MagicMock, logged_in: Viewer
) -> None:
    preview_service.preview_markdown.side_effect = RateLimited(timedelta(seconds=30))

    response = client.post("/preview/markdown", data={"text": "x"})

    assert response.status_code == 429
    assert response.text == "Preview paused, too many requests."
    assert "retry-after" not in response.headers
