"""
Outgoing mail: the `Mailer` interface and the backends `Settings.mail_backend` selects.

Recipients are plaintext email addresses, which are never stored or logged: no backend logs
`to`, and `MailFailed` never carries it.
"""

import logging
from typing import Protocol, cast

import httpx2
from pydantic import SecretStr

from endless_moe.config import Settings

logger = logging.getLogger(__name__)


class MailFailed(Exception):
    """A message wasn't sent. Carries no recipient."""

    def __init__(self) -> None:
        super().__init__("mail send failed")


class Mailer(Protocol):
    async def send(self, *, to: str, subject: str, body: str) -> None:
        """Send a plain-text message to `to`; raises `MailFailed` if it isn't sent."""
        ...

    async def aclose(self) -> None:
        """Release connections; called once at shutdown."""
        ...


class ConsoleMailer:
    """
    Prints each message to stdout instead of sending it; local development only.

    Uses `print`, not logging, so messages reach `docker compose logs` without logging config;
    the integration tests read links from there. The recipient is printed as `<redacted>`.
    """

    async def send(self, *, to: str, subject: str, body: str) -> None:
        print(
            f"--- mail ---\nto: <redacted>\nsubject: {subject}\n\n{body}\n--- end mail ---",
            flush=True,
        )

    async def aclose(self) -> None:
        pass


class NoneMailer:
    """Refuses every message: the backend used when no provider is configured."""

    async def send(self, *, to: str, subject: str, body: str) -> None:
        raise MailFailed

    async def aclose(self) -> None:
        pass


class ResendMailer:
    """
    Sends through Resend's HTTP API (https://resend.com/docs/api-reference/emails/send-email).

    Failures are logged with the status code and Resend's error `name` only: error messages may
    contain the recipient, so the response body and `message` are never logged. No retries.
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
    """Build the backend `settings.mail_backend` names."""
    if settings.mail_backend == "resend":
        # set: the settings validator requires it for "resend"
        api_key = cast(SecretStr, settings.resend_api_key)
        return ResendMailer(api_key=api_key.get_secret_value(), sender=settings.mail_sender)
    if settings.mail_backend == "console":
        return ConsoleMailer()
    return NoneMailer()
