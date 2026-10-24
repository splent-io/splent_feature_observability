"""The channels an alert goes out through: email, Matrix and Telegram.

Each one is built from the OBSERVABILITY_* settings and has ``send(alert,
text)``, which raises ChannelError when the message did not go. An error
never repeats a credential: the Telegram bot token is part of the URL it
posts to, so neither the URL nor the library's own message (which quotes
it) reaches the log.

- **email** goes through splent_feature_mail's MailService and its outbox,
  so a mail the server refused is retried and shows on /admin/mail. It
  needs the database: during an outage of it, Matrix and Telegram are the
  channels that still reach someone.
- **matrix** posts an ``m.text`` message to a room with the access token of
  an account that has joined it (the Client-Server API, ``PUT
  /_matrix/client/v3/rooms/{room}/send/m.room.message/{txn}``).
- **telegram** posts with a bot's token to a chat it is a member of
  (``sendMessage`` of the Bot API).
"""

import uuid
from urllib.parse import quote

import requests

TELEGRAM_API = "https://api.telegram.org"

#: The longest text a channel is given. Telegram refuses more than 4096.
MAX_TEXT = 3500


class ChannelError(Exception):
    """The alert did not go out through this channel."""


def _cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _post(method: str, url: str, what: str, timeout: float, **kwargs):
    """Call ``url``, and say only what went wrong, never the URL."""
    try:
        response = requests.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise ChannelError(f"{what} did not answer ({type(exc).__name__}).") from None
    if response.status_code >= 300:
        raise ChannelError(f"{what} answered {response.status_code}.")
    return response


class EmailChannel:
    name = "email"

    def __init__(self, recipients, subject_prefix: str = ""):
        self.recipients = list(recipients)
        self.subject_prefix = subject_prefix

    def send(self, alert, text: str) -> None:
        from flask import current_app

        from splent_framework.services.service_locator import get_service_class

        if not self.recipients:
            raise ChannelError("OBSERVABILITY_EMAIL_TO names nobody.")
        try:
            mail = get_service_class(current_app, "MailService")()
        except KeyError:
            raise ChannelError(
                "No MailService: the email channel needs splent_feature_mail."
            ) from None
        subject = f"{self.subject_prefix} {alert.title}".strip()
        # sensitive=False: nothing in an alert opens anything, and a mail
        # the server refused is then retried from the outbox.
        if not mail.send(self.recipients, subject[:200], text, sensitive=False):
            raise ChannelError("MailService could not send it.")


class MatrixChannel:
    name = "matrix"

    def __init__(self, homeserver: str, room_id: str, token: str, timeout: float = 5):
        self.homeserver = (homeserver or "").rstrip("/")
        self.room_id = room_id
        self.token = token
        self.timeout = timeout

    def send(self, alert, text: str) -> None:
        url = (
            f"{self.homeserver}/_matrix/client/v3/rooms/{quote(self.room_id, safe='')}"
            f"/send/m.room.message/{uuid.uuid4().hex}"
        )
        _post(
            "PUT",
            url,
            "The Matrix homeserver",
            self.timeout,
            json={"msgtype": "m.text", "body": _cut(text)},
            headers={"Authorization": f"Bearer {self.token}"},
        )


class TelegramChannel:
    name = "telegram"

    def __init__(self, bot_token: str, chat_id: str, timeout: float = 5):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.timeout = timeout

    def send(self, alert, text: str) -> None:
        _post(
            "POST",
            f"{TELEGRAM_API}/bot{self.bot_token}/sendMessage",
            "Telegram",
            self.timeout,
            json={
                "chat_id": self.chat_id,
                "text": _cut(text),
                "disable_web_page_preview": True,
            },
        )


def build_channels(config, names, prefix: str = "") -> dict:
    """The channels ``names`` asks for that have what they need, by name.
    What is missing is check_settings' to say. ``prefix`` heads a mail's
    subject, as it heads every alert."""
    timeout = config.get("OBSERVABILITY_HTTP_TIMEOUT") or 5
    built = {}
    for name in names:
        if name == "email" and config.get("OBSERVABILITY_EMAIL_TO"):
            built[name] = EmailChannel(config["OBSERVABILITY_EMAIL_TO"], prefix)
        elif name == "matrix" and all(
            config.get(key)
            for key in (
                "OBSERVABILITY_MATRIX_HOMESERVER",
                "OBSERVABILITY_MATRIX_ROOM_ID",
                "OBSERVABILITY_MATRIX_TOKEN",
            )
        ):
            built[name] = MatrixChannel(
                config["OBSERVABILITY_MATRIX_HOMESERVER"],
                config["OBSERVABILITY_MATRIX_ROOM_ID"],
                config["OBSERVABILITY_MATRIX_TOKEN"],
                timeout,
            )
        elif name == "telegram" and all(
            config.get(key)
            for key in (
                "OBSERVABILITY_TELEGRAM_BOT_TOKEN",
                "OBSERVABILITY_TELEGRAM_CHAT_ID",
            )
        ):
            built[name] = TelegramChannel(
                config["OBSERVABILITY_TELEGRAM_BOT_TOKEN"],
                config["OBSERVABILITY_TELEGRAM_CHAT_ID"],
                timeout,
            )
    return built
