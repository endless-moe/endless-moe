from collections.abc import Iterator
from unittest.mock import create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import (
    get_auth,
    get_ban_service,
    get_conversation_service,
    get_group_service,
    get_modmail_service,
    get_notification_service,
    get_report_service,
    get_tag_list_service,
)
from endless_moe.main import app
from endless_moe.services.auth import AuthService
from endless_moe.services.bans import BanService
from endless_moe.services.conversations import ConversationService
from endless_moe.services.groups import GroupService
from endless_moe.services.modmail import ModmailService
from endless_moe.services.notifications import NotificationService
from endless_moe.services.reports import ReportService
from endless_moe.services.tag_list import TagListService
from endless_moe.templating import templates


@pytest.fixture
def client() -> Iterator[TestClient]:
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = None
    conversation_service = create_autospec(ConversationService, instance=True)
    conversation_service.unread_count.return_value = 0
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_conversation_service] = lambda: conversation_service
    app.dependency_overrides[get_group_service] = lambda: create_autospec(
        GroupService, instance=True
    )
    app.dependency_overrides[get_modmail_service] = lambda: create_autospec(
        ModmailService, instance=True
    )
    app.dependency_overrides[get_report_service] = lambda: create_autospec(
        ReportService, instance=True
    )
    app.dependency_overrides[get_ban_service] = lambda: create_autospec(BanService, instance=True)
    app.dependency_overrides[get_notification_service] = lambda: create_autospec(
        NotificationService, instance=True
    )
    app.dependency_overrides[get_tag_list_service] = lambda: create_autospec(
        TagListService, instance=True
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_base_loads_htmx(client: TestClient) -> None:
    text = client.get("/login").text

    assert """<meta name="htmx-config" content='{"prefix":""}'>""" in text
    htmx = text.index('<script src="http://testserver/static/js/htmx-4.0.2.min.js" defer>')
    forms = text.index('<script src="http://testserver/static/js/htmx-forms.js" defer>')
    tag_input = text.index('<script src="http://testserver/static/js/tag-input.js" defer>')
    assert text.index('<meta name="htmx-config"') < htmx < forms < tag_input


def test_form_attrs() -> None:
    template = templates.env.from_string(
        '{% from "macros/htmx.html" import form_attrs %}<form {{ form_attrs("/x") }}>'
    )

    html = template.render()

    for attribute in [
        'hx-post="/x"',
        'hx-target="this"',
        'hx-swap="outerHTML"',
        'hx-status:4xx="swap:none"',
        'hx-status:5xx="swap:none"',
        'hx-status:422="swap:outerHTML"',
        'hx-status:429="swap:outerHTML"',
        'hx-disable="find [type=submit]"',
    ]:
        assert attribute in html


def test_form_attrs_target_and_swap() -> None:
    template = templates.env.from_string(
        '{% from "macros/htmx.html" import form_attrs %}'
        '<form {{ form_attrs("/x", target="#y", swap="innerHTML") }}>'
    )

    html = template.render()

    assert 'hx-target="#y"' in html
    assert 'hx-status:422="swap:innerHTML"' in html
