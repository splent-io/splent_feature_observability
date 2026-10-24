"""Email, Matrix and Telegram, with the network mocked."""

import pytest
import requests
from flask import Flask

from splent_framework.services.service_locator import register_service
from splent_io.splent_feature_observability import channels
from splent_io.splent_feature_observability.alerts import Alert
from splent_io.splent_feature_observability.channels import (
    ChannelError,
    EmailChannel,
    MatrixChannel,
    TelegramChannel,
    build_channels,
)

ALERT = Alert(key="k", title="Not ready: the database check fails")


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class _Calls(list):
    """The requests made, and ``answer``: what the next one gets."""


@pytest.fixture
def calls(monkeypatch):
    made = _Calls()
    answer = {"status": 200, "raises": None}

    def request(method, url, timeout=None, **kwargs):
        made.append({"method": method, "url": url, "timeout": timeout, **kwargs})
        if answer["raises"]:
            raise answer["raises"]
        return FakeResponse(answer["status"])

    monkeypatch.setattr(channels.requests, "request", request)
    made.answer = answer
    return made


def test_matrix_puts_a_message_in_the_room(calls):
    MatrixChannel("https://matrix.org/", "!abc:matrix.org", "syt_secret", 7).send(
        ALERT, "the text"
    )

    (call,) = calls
    assert call["method"] == "PUT"
    assert call["url"].startswith(
        "https://matrix.org/_matrix/client/v3/rooms/%21abc%3Amatrix.org/send/m.room.message/"
    )
    assert call["headers"] == {"Authorization": "Bearer syt_secret"}
    assert call["json"] == {"msgtype": "m.text", "body": "the text"}
    assert call["timeout"] == 7


def test_each_matrix_message_has_its_own_transaction(calls):
    channel = MatrixChannel("https://matrix.org", "!abc:matrix.org", "t")
    channel.send(ALERT, "one")
    channel.send(ALERT, "two")
    assert calls[0]["url"] != calls[1]["url"]


def test_telegram_posts_to_the_chat(calls):
    TelegramChannel("123:SECRET", "-1001", 5).send(ALERT, "the text")

    (call,) = calls
    assert (call["method"], call["url"]) == (
        "POST",
        "https://api.telegram.org/bot123:SECRET/sendMessage",
    )
    assert call["json"] == {
        "chat_id": "-1001",
        "text": "the text",
        "disable_web_page_preview": True,
    }


def test_a_long_text_is_cut(calls):
    TelegramChannel("t", "1").send(ALERT, "x" * 10000)
    assert len(calls[0]["json"]["text"]) == channels.MAX_TEXT


@pytest.mark.parametrize(
    "channel",
    [
        TelegramChannel("123:SECRET", "-1001"),
        MatrixChannel("https://matrix.org", "!abc:matrix.org", "SECRET"),
    ],
)
def test_a_failure_never_repeats_the_credential(calls, channel):
    calls.answer["raises"] = requests.ConnectionError(
        "Max retries exceeded with url: /bot123:SECRET/sendMessage"
    )
    with pytest.raises(ChannelError) as failed:
        channel.send(ALERT, "x")
    assert "SECRET" not in str(failed.value)
    assert "ConnectionError" in str(failed.value)

    calls.answer.update(raises=None, status=401)
    with pytest.raises(ChannelError, match="answered 401"):
        channel.send(ALERT, "x")


class FakeMail:
    sent = []
    answer = True

    def send(self, to, subject, body, reply_to=None, *, html=None, sensitive=None):
        FakeMail.sent.append((to, subject, body, sensitive))
        return FakeMail.answer


@pytest.fixture
def mail_app():
    FakeMail.sent, FakeMail.answer = [], True
    app = Flask(__name__)
    register_service(app, "MailService", FakeMail)
    return app


def test_email_goes_through_mailservice(mail_app):
    with mail_app.app_context():
        EmailChannel(["ops@example.org"], "[hub production]").send(ALERT, "the text")

    assert FakeMail.sent == [
        (
            ["ops@example.org"],
            "[hub production] Not ready: the database check fails",
            "the text",
            False,
        )
    ]


def test_email_that_mailservice_could_not_send_is_a_failure(mail_app):
    FakeMail.answer = False
    with mail_app.app_context(), pytest.raises(ChannelError):
        EmailChannel(["ops@example.org"]).send(ALERT, "x")


def test_email_without_the_mail_feature_says_so():
    with (
        Flask(__name__).app_context(),
        pytest.raises(ChannelError, match="splent_feature_mail"),
    ):
        EmailChannel(["ops@example.org"]).send(ALERT, "x")


def test_only_the_channels_with_what_they_need_are_built():
    config = {
        "OBSERVABILITY_EMAIL_TO": ["ops@example.org"],
        "OBSERVABILITY_MATRIX_HOMESERVER": "https://matrix.org",
        "OBSERVABILITY_MATRIX_ROOM_ID": "!abc:matrix.org",
        "OBSERVABILITY_MATRIX_TOKEN": "",
        "OBSERVABILITY_TELEGRAM_BOT_TOKEN": "t",
        "OBSERVABILITY_TELEGRAM_CHAT_ID": "1",
        "OBSERVABILITY_HTTP_TIMEOUT": 9,
    }

    built = build_channels(config, ["email", "matrix", "telegram"])

    assert sorted(built) == ["email", "telegram"]
    assert built["telegram"].timeout == 9
    assert build_channels(config, []) == {}
