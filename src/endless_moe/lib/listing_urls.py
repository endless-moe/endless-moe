"""Links from a post's tags and domain to a listing filtered by them."""

from urllib.parse import parse_qsl, urlencode, urlsplit

# a listing has one filter at a time. without a cursor the new listing starts at its first page
_REPLACED_KEYS = frozenset({"tag", "domain", "after", "before"})


def filter_url(base: str | None, group_path: str, key: str, value: str) -> str:
    """
    Get the URL of a listing filtered by `value`. `key` is the filter's query key.

    `base` is the path and query of the listing to filter. The new URL keeps its sort, period and
    scope and starts at the first page. If `base` is None, the group's listing is filtered.
    """
    if base is None:
        base = f"/~{group_path}"
    parts = urlsplit(base)
    query = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(name, kept_value) for name, kept_value in query if name not in _REPLACED_KEYS]
    return f"{parts.path}?{urlencode([*kept, (key, value)])}"
