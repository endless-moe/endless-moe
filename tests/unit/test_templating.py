from datetime import UTC, datetime, timedelta

from endless_moe.templating import templates


def test_age_filter() -> None:
    template = templates.env.from_string("{{ then | age }}")

    assert template.render(then=datetime.now(UTC) - timedelta(hours=2)) == "2 hours ago"


def test_invite_code_filter() -> None:
    template = templates.env.from_string("{{ code | invite_code }}")

    assert template.render(code="ABCDEFGHJKMNPQR") == "ABCDE-FGHJK-MNPQR"
