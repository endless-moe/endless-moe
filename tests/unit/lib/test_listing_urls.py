import pytest

from endless_moe.lib.listing_urls import filter_url


@pytest.mark.parametrize(
    ("base", "key", "value", "url"),
    [
        (None, "tag", "ask.survey", "/~anime?tag=ask.survey"),
        ("/", "tag", "ask", "/?tag=ask"),
        ("/~manga?sort=new&period=7d", "tag", "ask", "/~manga?sort=new&period=7d&tag=ask"),
        # the old filter and the cursors are dropped
        ("/?tag=news&sort=new&after=abc12", "tag", "ask", "/?sort=new&tag=ask"),
        ("/?domain=a.com&before=abc12", "tag", "ask", "/?tag=ask"),
        ("/?all_groups=1&tag=ask", "domain", "example.com", "/?all_groups=1&domain=example.com"),
        ("/~anime?all_subgroups=1", "tag", "ask", "/~anime?all_subgroups=1&tag=ask"),
        (None, "tag", "series.a&b=c #1 100%+", "/~anime?tag=series.a%26b%3Dc+%231+100%25%2B"),
        (None, "tag", "series.葬送", "/~anime?tag=series.%E8%91%AC%E9%80%81"),
        (None, "domain", "2001:db8::1", "/~anime?domain=2001%3Adb8%3A%3A1"),
    ],
)
def test_filter_url(base: str | None, key: str, value: str, url: str) -> None:
    assert filter_url(base, "anime", key, value) == url
