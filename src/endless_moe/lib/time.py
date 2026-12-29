"""Human-readable descriptions of timestamps, e.g. how long ago a post was made."""

from datetime import UTC, datetime


def _ago(count: int, unit: str) -> str:
    return f"{count} {unit}{'' if count == 1 else 's'} ago"


def describe_age(then: datetime, now: datetime) -> str:
    """
    Describe how long before `now` a time was, like "3 hours ago".

    Less than a minute ago or in the future is "just now". From 30 days on it's the UTC date.
    """
    seconds = (now - then).total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return _ago(minutes, "minute")
    hours = minutes // 60
    if hours < 24:
        return _ago(hours, "hour")
    days = hours // 24
    if days < 30:
        return _ago(days, "day")
    return then.astimezone(UTC).strftime("%Y-%m-%d")
