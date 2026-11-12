import json

import httpx2
import pytest

from endless_moe.config import Settings
from endless_moe.connectors.mail import (
    ConsoleMailer,
    MailFailed,
    NoneMailer,
    ResendMailer,
    create_mailer,
)

ADDRESS = "someone@example.com"


async def test_console_mailer_output(capsys: pytest.CaptureFixture[str]) -> None:
    await ConsoleMailer().send(to=ADDRESS, subject="Hello", body="Line one\nLine two")

    out = capsys.readouterr().out
    assert out == (
        "--- mail ---\nto: <redacted>\nsubject: Hello\n\nLine one\nLine two\n--- end mail ---\n"
    )
    assert ADDRESS not in out


async def test_none_mailer_raises_without_address() -> None:
    with pytest.raises(MailFailed) as caught:
        await NoneMailer().send(to=ADDRESS, subject="Hello", body="Body")

    assert ADDRESS not in str(caught.value)
    assert all(ADDRESS not in str(arg) for arg in caught.value.args)


async def test_console_and_none_aclose() -> None:
    await ConsoleMailer().aclose()
    await NoneMailer().aclose()


async def test_resend_mailer_request() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json={"id": "abc"})

    mailer = ResendMailer(
        api_key="key", sender="site <noreply@site.test>", transport=httpx2.MockTransport(handler)
    )
    await mailer.send(to=ADDRESS, subject="Hello", body="Body")

    [request] = requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == "Bearer key"
    assert json.loads(request.content) == {
        "from": "site <noreply@site.test>",
        "to": [ADDRESS],
        "subject": "Hello",
        "text": "Body",
    }


async def test_resend_mailer_error_status(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            422, json={"name": "validation_error", "message": f"Invalid `to` field: {ADDRESS}"}
        )

    mailer = ResendMailer(
        api_key="key", sender="s@site.test", transport=httpx2.MockTransport(handler)
    )
    with pytest.raises(MailFailed) as caught:
        await mailer.send(to=ADDRESS, subject="Hello", body="Body")

    assert "422" in caplog.text
    assert "validation_error" in caplog.text
    assert ADDRESS not in caplog.text
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


async def test_resend_mailer_non_json_error(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, text="Internal Server Error")

    mailer = ResendMailer(
        api_key="key", sender="s@site.test", transport=httpx2.MockTransport(handler)
    )
    with pytest.raises(MailFailed):
        await mailer.send(to=ADDRESS, subject="Hello", body="Body")

    assert "500" in caplog.text


async def test_resend_mailer_transport_error(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(f"connection failed sending to {ADDRESS}", request=request)

    mailer = ResendMailer(
        api_key="key", sender="s@site.test", transport=httpx2.MockTransport(handler)
    )
    with pytest.raises(MailFailed) as caught:
        await mailer.send(to=ADDRESS, subject="Hello", body="Body")

    assert "ConnectError" in caplog.text
    assert ADDRESS not in caplog.text
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


async def test_resend_mailer_aclose() -> None:
    mailer = ResendMailer(
        api_key="key",
        sender="s@site.test",
        transport=httpx2.MockTransport(lambda request: httpx2.Response(200)),
    )

    await mailer.aclose()

    with pytest.raises(RuntimeError):
        await mailer.send(to=ADDRESS, subject="Hello", body="Body")


def test_create_mailer_console() -> None:
    assert isinstance(
        create_mailer(Settings(mail_backend="console", environment="local")), ConsoleMailer
    )


def test_create_mailer_resend() -> None:
    settings = Settings(mail_backend="resend", resend_api_key="re_secret")

    assert isinstance(create_mailer(settings), ResendMailer)


def test_create_mailer_none_by_default() -> None:
    assert isinstance(create_mailer(Settings()), NoneMailer)
