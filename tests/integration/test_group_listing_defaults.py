import re
from collections.abc import Callable

import httpx2
import pytest

from tests.integration.conftest import BASE_URL, Member

NEW_WEEK = {"sort": "new", "period": "7d"}
ACTIVITY_ALL = {"sort": "activity", "period": "all"}


def _current(client: httpx2.Client, path: str) -> list[str]:
    """Return the sort and period the listing at `path` shows as current."""
    response = client.get(path)
    assert response.status_code == 200
    controls = response.text[response.text.index('<nav class="listing-controls"') :]
    # a group with subgroups has a third current link, after these two
    return re.findall(r'aria-current="page">([^<]*)</a>', controls[: controls.index("</nav>")])[:2]


def test_group_default(register: Callable[[], Member]) -> None:
    reader, other = register().client, register().client
    page = "/~anime.rewatches?sort=new&period=7d"
    assert "Set as default</button>" in reader.get(page).text

    saved = reader.post(
        "/~anime.rewatches/listing-default",
        data=NEW_WEEK,
        headers={"Referer": f"{BASE_URL}{page}"},
    )

    assert saved.status_code == 303
    assert saved.headers["location"] == page
    after = reader.get(page).text
    assert "Set as default" not in after
    assert "Clear default</button>" in after
    assert _current(reader, "/~anime.rewatches") == ["New", "7 days"]
    assert _current(reader, "/~anime.rewatches?sort=activity") == ["Activity", "All time"]
    assert _current(reader, "/~anime") == ["Activity", "All time"]
    assert _current(other, "/~anime.rewatches") == ["Activity", "All time"]


def test_home_default(register: Callable[[], Member]) -> None:
    reader = register().client

    saved = reader.post(
        "/preferences/account", data={"home_sort": "new", "home_period": "7d", "next": "/"}
    )

    assert saved.status_code == 303
    assert saved.headers["location"] == "/"
    assert _current(reader, "/") == ["New", "7 days"]
    assert _current(reader, "/~anime") == ["New", "7 days"]

    # a group's saved default wins over the home default even if it's the site's own default
    assert reader.post("/~anime/listing-default", data=ACTIVITY_ALL).status_code == 303
    assert _current(reader, "/~anime") == ["Activity", "All time"]
    assert _current(reader, "/") == ["New", "7 days"]

    cleared = reader.post(
        "/~anime/listing-default/clear", headers={"Referer": f"{BASE_URL}/~anime?sort=old"}
    )
    assert cleared.status_code == 303
    assert cleared.headers["location"] == "/~anime"
    assert _current(reader, "/~anime") == ["New", "7 days"]


@pytest.mark.parametrize("route", ["listing-default", "listing-default/clear"])
def test_group_default_logged_out(client: httpx2.Client, route: str) -> None:
    response = client.post(f"/~anime/{route}", data=NEW_WEEK)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
