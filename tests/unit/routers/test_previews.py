from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.rate_limits import RateLimited
from endless_moe.models.viewer import Viewer
from endless_moe.services.previews import PreviewInvalid


def test_preview_logged_out(client: TestClient, preview_service: MagicMock) -> None:
    response = client.post("/preview/markdown", data={"text": "**b**"})

    assert response.status_code == 401
    assert response.text == ""
    preview_service.preview_markdown.assert_not_awaited()


@pytest.mark.parametrize(
    ("data", "text"),
    [
        ({"text": "**b**"}, "**b**"),
        # htmx sends the whole form the textarea is in
        ({"text": "x", "tags": "a", "title": "T", "parent": "abc123"}, "x"),
    ],
)
def test_preview(
    client: TestClient,
    preview_service: MagicMock,
    logged_in: Viewer,
    data: dict[str, str],
    text: str,
) -> None:
    preview_service.preview_markdown.return_value = "<p><strong>b</strong></p>\n"

    response = client.post("/preview/markdown", data=data)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == "<p><strong>b</strong></p>\n"
    preview_service.preview_markdown.assert_awaited_once_with(viewer=logged_in, text=text)


def test_preview_blank(client: TestClient, preview_service: MagicMock, logged_in: Viewer) -> None:
    preview_service.preview_markdown.return_value = ""

    response = client.post("/preview/markdown", data={})

    assert response.status_code == 200
    assert response.text == ""
    preview_service.preview_markdown.assert_awaited_once_with(viewer=logged_in, text="")


@pytest.mark.parametrize(
    ("error", "status", "body"),
    [
        (
            PreviewInvalid("Text may not exceed 50000 characters."),
            422,
            "Text may not exceed 50000 characters.",
        ),
        (RateLimited(timedelta(seconds=30)), 429, "Preview paused, too many requests."),
    ],
)
def test_preview_refused(
    client: TestClient,
    preview_service: MagicMock,
    logged_in: Viewer,
    error: Exception,
    status: int,
    body: str,
) -> None:
    preview_service.preview_markdown.side_effect = error

    response = client.post("/preview/markdown", data={"text": "x"})

    assert response.status_code == status
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == body
    assert "retry-after" not in response.headers
