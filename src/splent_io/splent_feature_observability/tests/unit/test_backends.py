"""The backends: the Sentry SDK set up without personal data, and the email
backend's one mail per kind of error."""

import logging
import threading

import pytest

from splent_io.splent_feature_observability import backends
from splent_io.splent_feature_observability.alerts import SENDER_THREAD
from splent_io.splent_feature_observability.backends import (
    EmailBackend,
    NoBackend,
    SentryBackend,
    fingerprint,
    location,
)
from splent_io.splent_feature_observability.scrub import scrub_event
from splent_io.splent_feature_observability.tests.conftest import FakeChannel

DSN = "https://0123abcd@glitchtip.example.org/3"


def _raise(message):
    raise ValueError(message)


def _caught(message):
    try:
        _raise(message)
    except ValueError as exc:
        return exc


def test_the_same_error_at_the_same_place_has_one_fingerprint():
    first, second = _caught("for ada@example.org"), _caught("for bob@example.org")

    assert fingerprint(first) == fingerprint(second)
    assert fingerprint(first).startswith("builtins.ValueError@")
    assert fingerprint(first).endswith("test_backends.py:_raise")
    assert location(first)[2] == "_raise"
    assert location(ValueError("never raised")) is None


@pytest.fixture
def sentry(monkeypatch):
    import sentry_sdk

    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: calls.append(kwargs))
    return calls


@pytest.mark.parametrize("name", ["glitchtip", "sentry"])
def test_glitchtip_and_sentry_start_the_sdk_without_personal_data(
    make_app, sentry, name
):
    app = make_app(
        OBSERVABILITY_BACKEND=name,
        OBSERVABILITY_DSN=DSN,
        OBSERVABILITY_SAMPLE_RATE=0.5,
        OBSERVABILITY_TRACES_SAMPLE_RATE=0.1,
        OBSERVABILITY_ENVIRONMENT="staging",
        OBSERVABILITY_RELEASE="uvlhub@3.0.0",
    )

    (options,) = sentry
    assert options["dsn"] == DSN
    assert (options["environment"], options["release"]) == ("staging", "uvlhub@3.0.0")
    assert (options["sample_rate"], options["traces_sample_rate"]) == (0.5, 0.1)
    assert options["send_default_pii"] is False
    assert options["include_local_variables"] is False
    assert options["max_request_body_size"] == "never"
    assert options["before_send"] is scrub_event
    assert app.extensions["splent_observability"].backend.name == name


def test_a_backend_without_its_dsn_stays_off_outside_production(make_app, sentry):
    app = make_app(OBSERVABILITY_BACKEND="glitchtip")

    assert sentry == []
    assert isinstance(app.extensions["splent_observability"].backend, NoBackend)


def test_a_degraded_report_reaches_sentry_as_a_warning(monkeypatch):
    import sentry_sdk

    from splent_framework.observability import Degradation

    sent = []
    monkeypatch.setattr(sentry_sdk, "capture_message", lambda m, **k: sent.append(m))
    SentryBackend("glitchtip").report_degraded(
        Degradation("explore", "The search index is unreachable.")
    )
    assert sent == ["explore: The search index is unreachable."]


@pytest.fixture
def mailed(make_app):
    report = FakeChannel("report")
    app = make_app(
        OBSERVABILITY_BACKEND="email", OBSERVABILITY_EMAIL_TO=["ops@example.org"]
    )
    observer = app.extensions["splent_observability"]
    assert isinstance(observer.backend, EmailBackend)
    observer.dispatcher.channels["report"] = report
    return report


def test_the_email_backend_mails_an_error_logged_with_its_traceback(mailed):
    try:
        _raise("for ada@example.org")
    except ValueError:
        logging.getLogger("splent_io.splent_feature_dataset").exception("Upload failed")

    ((alert, text),) = mailed.sent
    assert alert.title == "Error: ValueError: for [email]"
    assert "Logged by splent_io.splent_feature_dataset at ERROR." in text
    assert "Traceback:" in text and "_raise" in text
    assert "ada@example.org" not in text
    assert text.startswith("[hub testing] Error:")


def test_the_same_error_is_mailed_once_per_window(mailed):
    for _ in range(3):
        logging.getLogger("x").error("The Zenodo token was refused")

    assert len(mailed.sent) == 1


def test_warnings_its_own_lines_and_its_sender_are_not_mailed(mailed):
    logging.getLogger("x").warning("Only a warning")
    logging.getLogger("splent_io.splent_feature_observability.alerts").error("Own")
    thread = threading.Thread(
        target=lambda: logging.getLogger("x").error("From the sender"),
        name=SENDER_THREAD,
    )
    thread.start()
    thread.join()

    assert mailed.sent == []


def test_another_backend_takes_the_email_handler_off(make_app, mailed):
    make_app(OBSERVABILITY_BACKEND="none")
    logging.getLogger("x").error("After")

    assert mailed.sent == []
    assert backends._MAIL_HANDLER.backend is None


# ── The warnings of the root logger ──────────────────────────────────────────
# Python prints them to stderr itself only while the root has no handler. The
# email handler is one, and with it every feature's warnings left the
# container's log: UVLHub's Zenodo client said why it could not publish, to
# nobody, for twelve days.


@pytest.fixture
def bare_root(monkeypatch):
    """A root logger nobody set up, as in a deployed hub. Emptied when the
    test calls it, after pytest has put its own capture handlers there."""
    root = logging.getLogger()
    monkeypatch.setattr(backends._MAIL_HANDLER, "backend", None)

    def empty():
        monkeypatch.setattr(root, "handlers", [])
        return root

    return empty


def test_on_a_bare_root_the_warnings_are_still_printed(bare_root):
    bare_root = bare_root()
    EmailBackend(None, None, 60).start(None)
    EmailBackend(None, None, 60).start(None)

    assert bare_root.handlers == [backends._CONSOLE_HANDLER, backends._MAIL_HANDLER]
    assert backends._CONSOLE_HANDLER.level == logging.WARNING


def test_a_root_someone_set_up_keeps_its_own_console(bare_root):
    bare_root = bare_root()
    theirs = logging.StreamHandler()
    bare_root.addHandler(theirs)

    EmailBackend(None, None, 60).start(None)

    assert bare_root.handlers == [theirs, backends._MAIL_HANDLER]


def _record(name):
    return logging.LogRecord(name, logging.WARNING, __file__, 1, "m", None, None)


def test_a_line_is_printed_once(monkeypatch, tmp_path):
    from logging.handlers import RotatingFileHandler

    printed = backends._NotPrintedYet()
    feature = logging.getLogger("splent_io.splent_feature_x.services")
    flask_app = logging.getLogger("a_hub")
    file_only = logging.getLogger("a_hub_files")
    quiet = logging.getLogger("a_quiet_one")
    monkeypatch.setattr(flask_app, "handlers", [logging.StreamHandler()])
    monkeypatch.setattr(
        file_only, "handlers", [RotatingFileHandler(tmp_path / "app.log")]
    )
    monkeypatch.setattr(quiet, "propagate", False)

    assert printed.filter(_record(feature.name)) is True
    assert printed.filter(_record(file_only.name)) is True
    # app.logger prints its own lines; they still reach the root.
    assert printed.filter(_record(flask_app.name)) is False
    assert printed.filter(_record("a_hub.child")) is False
    assert printed.filter(_record(quiet.name)) is False
    file_only.handlers[0].close()
