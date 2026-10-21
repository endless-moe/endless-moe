from fastapi.testclient import TestClient

from endless_moe.main import app

client = TestClient(app)


def test_unknown_page_renders_html() -> None:
    response = client.get("/no-such-page")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "404 Not Found" in response.text
    assert 'href="/"' in response.text


def test_method_not_allowed_keeps_allow_header() -> None:
    response = client.get("/logout")

    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert "405 Method Not Allowed" in response.text


def test_utility_routes_keep_json() -> None:
    response = client.get("/utility/no-such-check")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
