from splent_framework.fixtures.fixtures import *  # noqa: F401,F403
import tomllib
from pathlib import Path

import pytest
from flask import Flask

PYPROJECT = Path(__file__).resolve().parents[4] / "pyproject.toml"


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
    """A bare Flask app with the feature's defaults, resolved as the boot
    does, these settings and its alert state in tmp_path, watched by the
    feature (observer.start)."""
    from splent_framework.params import runtime
    from splent_framework.params.schema import read_pyproject

    from splent_io.splent_feature_observability import config
    from splent_io.splent_feature_observability.backends import stop_email_reports

    if not PYPROJECT.is_file():
        pytest.skip("an installed package ships no pyproject.toml")
    declared = read_pyproject(
        "splent_feature_observability", tomllib.loads(PYPROJECT.read_text())
    )
    for key in list(__import__("os").environ):
        if key.startswith("OBSERVABILITY_"):
            monkeypatch.delenv(key)

    def make(start=True, **settings):
        app = Flask("observability_test")
        app.config.update(
            SECRET_KEY="test", TESTING=True, TASKS_MODE="sync", SITE_NAME="hub"
        )
        registry = runtime.ParamRegistry()
        registry.add(declared)
        app.extensions[runtime.PARAMS_KEY] = registry
        config.inject_config(app)
        runtime.resolve_feature(app, "splent_io.splent_feature_observability")
        app.config["OBSERVABILITY_STATE_DIR"] = str(tmp_path / "state")
        app.config.update(settings)
        if start:
            from splent_io.splent_feature_observability.observer import start as watch

            watch(app)
        return app

    yield make
    stop_email_reports()
