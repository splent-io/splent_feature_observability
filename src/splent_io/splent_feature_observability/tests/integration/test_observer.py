"""The three things the feature alerts on, in a running app: an unhandled
error in a request, a readiness check that fails and recovers, and a
service a feature reports degraded."""

import pytest

from splent_framework.health import register_readiness_check
from splent_framework.managers.health_manager import HealthManager
from splent_framework.observability import report_degraded
from splent_io.splent_feature_observability.tests.conftest import FakeChannel


@pytest.fixture
def watched(make_app):
    """An app that alerts a fake Matrix room, and the room."""

    def make(**settings):
        settings.setdefault("OBSERVABILITY_ALERT_CHANNELS", ["matrix"])
        settings.setdefault("OBSERVABILITY_MATRIX_HOMESERVER", "https://matrix.org")
        settings.setdefault("OBSERVABILITY_MATRIX_ROOM_ID", "!abc:matrix.org")
        settings.setdefault("OBSERVABILITY_MATRIX_TOKEN", "t")
        # An unhandled error answers 500 instead of reaching the test.
        settings.setdefault("PROPAGATE_EXCEPTIONS", False)
        app = make_app(**settings)
        room = FakeChannel("matrix")
        app.extensions["splent_observability"].dispatcher.channels["matrix"] = room
        return app, room

    return make


def _broken_view(app):
    @app.get("/datasets/<int:dataset_id>")
    def dataset_view(dataset_id):
        raise ValueError(f"no dataset for ada@example.org at {dataset_id}")

    return app.test_client()


def test_an_unhandled_error_is_alerted_once_per_window(watched):
    app, room = watched()
    client = _broken_view(app)

    for dataset_id in (1, 2, 3):
        response = client.get(
            f"/datasets/{dataset_id}", headers={"X-Request-ID": "req-00000001"}
        )
        assert response.status_code == 500

    ((alert, text),) = room.sent
    assert alert.title == "Unhandled ValueError: no dataset for [email] at 1"
    assert "Request: GET dataset_view, id req-00000001" in text
    assert "test_observer.py" in text
    assert "ada@example.org" not in text


def test_errors_can_be_left_to_the_backend(watched):
    app, room = watched(OBSERVABILITY_ALERT_ON=["readiness"])
    _broken_view(app).get("/datasets/1")
    assert room.sent == []


def test_with_the_email_backend_the_email_channel_is_not_told_twice(watched):
    app, room = watched(
        OBSERVABILITY_BACKEND="email",
        OBSERVABILITY_EMAIL_TO=["ops@example.org"],
        OBSERVABILITY_ALERT_CHANNELS=["email", "matrix"],
    )
    channels = app.extensions["splent_observability"].dispatcher.channels
    mailbox, report = FakeChannel("email"), FakeChannel("report")
    channels.update(email=mailbox, report=report)

    _broken_view(app).get("/datasets/1")

    assert len(room.sent) == 1
    assert mailbox.sent == []
    assert len(report.sent) == 1


def _probed(app, state):
    register_readiness_check("database", lambda: state["database"], app)
    HealthManager.init_app(app)
    return lambda: app.test_client().get("/readyz").status_code


def test_a_failing_check_is_alerted_after_the_grace_and_its_recovery_too(watched):
    app, room = watched(OBSERVABILITY_READINESS_GRACE_SECONDS=0)
    state = {"database": False}
    probe = _probed(app, state)

    assert probe() == 503
    assert probe() == 503
    state["database"] = True
    assert probe() == 200
    assert probe() == 200

    assert room.titles == [
        "Not ready: the database check fails",
        "Ready again: the database check passes",
    ]


def test_a_check_that_recovers_within_the_grace_wakes_nobody(watched):
    app, room = watched(OBSERVABILITY_READINESS_GRACE_SECONDS=600)
    state = {"database": False}
    probe = _probed(app, state)

    probe()
    state["database"] = True
    probe()

    assert room.sent == []


def test_a_degraded_service_is_alerted_once_per_window(watched):
    app, room = watched()
    with app.test_request_context(headers={"X-Request-ID": "req-00000002"}):
        for _ in range(3):
            report_degraded(
                "explore",
                "The search index is unreachable.",
                exc=ConnectionError("refused by es:9200"),
            )

    ((alert, text),) = room.sent
    assert alert.title == "Degraded: explore"
    assert text.splitlines()[1:] == [
        "The search index is unreachable.",
        "ConnectionError: refused by es:9200",
        "Request req-00000002.",
    ]


def test_without_a_channel_nothing_is_alerted_and_the_backend_still_hears(make_app):
    app = make_app()
    observer = app.extensions["splent_observability"]
    heard = []
    observer.backend.report_degraded = heard.append

    with app.app_context():
        report_degraded("mail", "The SMTP server refused the login.")

    assert observer.alert_channels == ()
    assert [report.feature for report in heard] == ["mail"]


def test_the_test_command_sends_through_every_channel(watched):
    from click.testing import CliRunner

    from splent_io.splent_feature_observability.commands import test

    app, room = watched()
    with app.app_context():
        result = CliRunner().invoke(test)

    assert result.exit_code == 0, result.output
    assert "matrix" in result.output and "sent" in result.output
    assert room.titles == ["Test alert"]


def test_the_test_command_fails_when_a_channel_does(watched):
    from click.testing import CliRunner

    from splent_io.splent_feature_observability.commands import test

    app, _ = watched()
    app.extensions["splent_observability"].dispatcher.channels["matrix"] = FakeChannel(
        "matrix", fails=RuntimeError("The Matrix homeserver answered 403.")
    )
    with app.app_context():
        result = CliRunner().invoke(test)

    assert result.exit_code == 1
    assert "answered 403" in result.output


def test_status_names_no_credential(watched):
    from click.testing import CliRunner

    from splent_io.splent_feature_observability.commands import status

    app, _ = watched(OBSERVABILITY_MATRIX_TOKEN="syt_secret_token")
    with app.app_context():
        result = CliRunner().invoke(status)

    assert result.exit_code == 0, result.output
    assert "alerts to      matrix" in result.output
    assert "syt_secret_token" not in result.output
