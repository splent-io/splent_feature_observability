"""The alert state the processes share, and the dispatcher."""

import logging
import os
import threading

from flask import Flask

from splent_io.splent_feature_observability import alerts
from splent_io.splent_feature_observability.alerts import (
    Alert,
    AlertState,
    Dispatcher,
)
from splent_io.splent_feature_observability.tests.conftest import FakeChannel


def test_the_same_alert_goes_once_per_window_and_counts_the_rest(tmp_path):
    state = AlertState(str(tmp_path))

    assert state.throttle("error:x", 60, now=1000) == 0
    assert state.throttle("error:x", 60, now=1010) is None
    assert state.throttle("error:x", 60, now=1020) is None
    assert state.throttle("error:y", 60, now=1020) == 0
    assert state.throttle("error:x", 60, now=1061) == 2
    assert state.throttle("error:x", 60, now=1070) is None


def test_two_processes_share_what_was_sent(tmp_path):
    # Two gunicorn workers: two states on the same directory.
    first, second = AlertState(str(tmp_path)), AlertState(str(tmp_path))

    assert first.throttle("readiness:database", 60, now=1000) == 0
    assert second.throttle("readiness:database", 60, now=1001) is None


def test_forgetting_lets_the_next_one_through(tmp_path):
    state = AlertState(str(tmp_path))
    state.throttle("k", 60, now=1000)
    state.forget("k")
    assert state.throttle("k", 60, now=1001) == 0


def test_a_failing_check_keeps_since_when_and_recovers_once(tmp_path):
    state = AlertState(str(tmp_path))

    assert state.failing("database", now=1000) == 1000
    assert state.failing("database", now=1030) == 1000
    state.failing("search", now=1030)
    state.alerted("database")

    assert state.recovered(["search"]) == [
        {"name": "database", "since": 1000, "alerted": True}
    ]
    assert state.recovered(["search"]) == []
    assert [entry["name"] for entry in state.recovered([])] == ["search"]


def test_a_directory_that_cannot_be_written_falls_back_to_the_process(tmp_path, caplog):
    blocked = tmp_path / "file"
    blocked.write_text("not a directory")
    state = AlertState(str(blocked / "state"))

    with caplog.at_level(logging.WARNING):
        assert state.throttle("k", 60, now=1000) == 0
        assert state.throttle("k", 60, now=1001) is None
    assert "cannot be written" in caplog.text


def test_the_state_files_are_the_owners_only(tmp_path):
    state = AlertState(str(tmp_path / "state"))
    state.throttle("k", 60)
    assert oct(os.stat(tmp_path / "state").st_mode & 0o777) == "0o700"


def _dispatcher(sync=True, **channels):
    app = Flask(__name__)
    return Dispatcher(app, channels, prefix="[hub production]", sync=sync)


def test_an_alert_goes_to_the_channels_it_names_or_to_all():
    matrix, mail = FakeChannel("matrix"), FakeChannel("email")
    dispatcher = _dispatcher(matrix=matrix, email=mail)

    dispatcher.submit(Alert(key="a", title="To all"))
    dispatcher.submit(Alert(key="b", title="To Matrix", channels=("matrix",)))
    dispatcher.submit(Alert(key="c", title="To nobody", channels=("telegram",)))

    assert matrix.titles == ["To all", "To Matrix"]
    assert mail.titles == ["To all"]


def test_the_text_is_headed_and_counts_what_was_held():
    matrix = FakeChannel("matrix")
    _dispatcher(matrix=matrix).submit(
        Alert(key="a", title="Not ready", text="Since 10:00.", held=3)
    )

    ((_, text),) = matrix.sent
    assert (
        text
        == "[hub production] Not ready\nSince 10:00.\n3 more like it since the last alert."
    )


def test_a_channel_that_fails_is_a_warning_and_the_others_still_go(caplog):
    broken, mail = FakeChannel("matrix", fails=RuntimeError("401")), FakeChannel()
    dispatcher = _dispatcher(matrix=broken, email=mail)

    with caplog.at_level(logging.WARNING):
        results = dispatcher.deliver(Alert(key="a", title="Boom"))

    assert results == {"matrix": "401", "email": None}
    assert mail.titles == ["Boom"]
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_outside_sync_mode_a_thread_sends_them():
    matrix = FakeChannel("matrix")
    dispatcher = _dispatcher(sync=False, matrix=matrix)

    dispatcher.submit(Alert(key="a", title="Later"))
    dispatcher._queue.join()

    assert matrix.titles == ["Later"]


class _SlowChannel(FakeChannel):
    def __init__(self, seconds):
        super().__init__("matrix")
        self.release = threading.Event()
        self.seconds = seconds

    def send(self, alert, text):
        self.release.wait(self.seconds)
        super().send(alert, text)


def test_a_process_that_ends_waits_for_the_alerts_it_queued(monkeypatch):
    # A command reports and ends at once; the sender is a daemon thread.
    registered = []
    monkeypatch.setattr(
        alerts.atexit, "register", lambda f, *a: registered.append((f, a))
    )
    slow = _SlowChannel(seconds=0.3)
    dispatcher = _dispatcher(sync=False, matrix=slow)

    dispatcher.submit(Alert(key="a", title="Found something"))

    ((wait, args),) = registered
    assert wait == dispatcher.wait and args == (alerts.EXIT_WAIT,)
    assert dispatcher.wait(5) is True
    assert slow.titles == ["Found something"]


def test_the_wait_at_the_end_has_a_limit(caplog):
    slow = _SlowChannel(seconds=5)
    dispatcher = _dispatcher(sync=False, matrix=slow)
    dispatcher.submit(Alert(key="a", title="Stuck"))

    with caplog.at_level(logging.WARNING):
        assert dispatcher.wait(0.2) is False
    assert "were not sent before the end" in caplog.text
    slow.release.set()
    assert dispatcher.wait(5) is True


def test_with_nothing_queued_the_end_does_not_wait():
    assert _dispatcher(sync=False, matrix=FakeChannel()).wait(0) is True
