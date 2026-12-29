from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.rate_limits import RateLimited
from endless_moe.models.viewer import Viewer


@pytest.mark.parametrize(
    ("params", "q"), [({"q": "series.a & b"}, "series.a & b"), ({}, "")], ids=["q", "missing"]
)
def test_suggest(
    client: TestClient,
    tag_suggest_service: MagicMock,
    logged_in: Viewer,
    params: dict[str, str],
    q: str,
) -> None:
    tag_suggest_service.suggest.return_value = ["series.a & b", "series.</script>"]

    response = client.get("/tags/suggest", params=params)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"tags": ["series.a & b", "series.</script>"]}
    tag_suggest_service.suggest.assert_awaited_once_with(viewer=logged_in, q=q)


def test_suggest_logged_out(client: TestClient, tag_suggest_service: MagicMock) -> None:
    response = client.get("/tags/suggest", params={"q": "series."})

    assert response.status_code == 401
    assert response.text == ""
    tag_suggest_service.suggest.assert_not_awaited()


def test_suggest_rate_limited(
    client: TestClient, tag_suggest_service: MagicMock, logged_in: Viewer
) -> None:
    tag_suggest_service.suggest.side_effect = RateLimited(timedelta(seconds=30))

    response = client.get("/tags/suggest", params={"q": "series."})

    assert response.status_code == 429
    assert response.text == ""
