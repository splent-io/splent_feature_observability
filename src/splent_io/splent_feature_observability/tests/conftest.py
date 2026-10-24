from splent_framework.fixtures.fixtures import *  # noqa: F401,F403
import pytest
from flask import Flask


class FakeChannel:
    """A channel that keeps what it was given, or fails as told."""

    def __init__(self, name="fake", fails=None):
        self.name = name
        self.fails = fails
        self.sent = []

    def send(self, alert, text):
        if self.fails:
            raise self.fails
        self.sent.append((alert, text))

    @property
    def titles(self):
        return [alert.title for alert, _ in self.sent]


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    """A bare Flask app with the feature's defaults, these settings and its
    alert state in tmp_path, watched by the feature (observer.start)."""
    from splent_io.splent_feature_observability import config
    from splent_io.splent_feature_observability.backends import stop_email_reports

    for key in list(__import__("os").environ):
        if key.startswith("OBSERVABILITY_"):
            monkeypatch.delenv(key)

    def make(start=True, **settings):
        app = Flask("observability_test")
        app.config.update(
            SECRET_KEY="test",
            TESTING=True,
            TASKS_MODE="sync",
            SITE_NAME="hub",
            OBSERVABILITY_STATE_DIR=str(tmp_path / "state"),
        )
        config.inject_config(app)
        app.config.update(settings)
        if start:
            from splent_io.splent_feature_observability.observer import start as watch

            watch(app)
        return app

    yield make
    stop_email_reports()
