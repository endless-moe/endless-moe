"""
Outgoing mail. `Settings.mail_backend` selects the backend.

Email addresses are never stored or logged as plain text. Backends must not log `to` or put it in an
exception.
"""

import logging
from typing import Protocol, cast

import httpx2
from pydantic import SecretStr

from endless_moe.config import Settings

logger = logging.getLogger(__name__)


class MailFailed(Exception):
    def __init__(self) -> None:
        super().__init__("mail send failed")


class Mailer(Protocol):
    async def send(self, *, to: str, subject: str, body: str) -> None:
        """Send a plain-text message. `MailFailed` means it wasn't sent."""
        ...

    async def aclose(self) -> None:
        """Release connections at shutdown."""
        ...


class ConsoleMailer:
    """
    Prints messages instead of sending them. Only for local development.

    Uses `print` so messages reach `docker compose logs` without any logging config. The integration
    tests read links from there.
    """

    async def send(self, *, to: str, subject: str, body: str) -> None:
        print(
            f"--- mail ---\nto: <redacted>\nsubject: {subject}\n\n{body}\n--- end mail ---",
            flush=True,
        )

    async def aclose(self) -> None:
        pass


class NoneMailer:
    """Refuses every message. Used when no mail provider is configured."""

    async def send(self, *, to: str, subject: str, body: str) -> None:
        raise MailFailed

    async def aclose(self) -> None:
        pass


class ResendMailer:
    """
    Sends through Resend's HTTP API (https://resend.com/docs/api-reference/emails/send-email).

    Failed messages aren't retried. Only the status code and Resend's error `name` are logged
    because the rest of the response can contain the recipient.
    """

    def __init__(
        self, *, api_key: str, sender: str, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._sender = sender
        self._client = httpx2.AsyncClient(
            base_url="https://api.resend.com",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10,
            transport=transport,
        )

    async def send(self, *, to: str, subject: str, body: str) -> None:
        try:
            response = await self._client.post(
                "/emails",
                json={"from": self._sender, "to": [to], "subject": subject, "text": body},
            )
        except httpx2.HTTPError as error:
            # the exception's message and request can contain the recipient
            logger.warning("resend request failed: %s", type(error).__name__)
            raise MailFailed from None
        if not response.is_success:
            try:
                name = response.json().get("name")
            except ValueError, AttributeError:
                name = None
            logger.warning("resend returned %d: %s", response.status_code, name)
            raise MailFailed from None

    async def aclose(self) -> None:
        await self._client.aclose()


def create_mailer(settings: Settings) -> Mailer:
    if settings.mail_backend == "resend":
        # the settings validator requires it for "resend"
        api_key = cast(SecretStr, settings.resend_api_key)
        return ResendMailer(api_key=api_key.get_secret_value(), sender=settings.mail_sender)
    if settings.mail_backend == "console":
        return ConsoleMailer()
    return NoneMailer()
