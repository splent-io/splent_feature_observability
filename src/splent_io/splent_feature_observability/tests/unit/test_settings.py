"""check_settings: what no product means stops the start, what is not set
up yet is a warning outside production."""

import logging

import pytest

from splent_io.splent_feature_observability import settings
from splent_io.splent_feature_observability.settings import (
    ObservabilitySettingsError,
    check_settings,
)

DSN = "https://0123abcd@glitchtip.example.org/3"


def _production(app):
    app.config["TESTING"] = False
    app.config["DEBUG"] = False
    return app


@pytest.mark.parametrize(
    "dsn",
    ["glitchtip.example.org/3", "https://glitchtip.example.org/3", "https://k@host/"],
)
def test_a_dsn_that_is_not_one_stops_the_start(make_app, dsn):
    app = make_app(start=False, OBSERVABILITY_DSN=dsn)
    with pytest.raises(ObservabilitySettingsError):
        check_settings(app)


def test_a_room_alias_is_not_a_room_id(make_app):
    app = make_app(start=False, OBSERVABILITY_MATRIX_ROOM_ID="#ops:matrix.org")
    with pytest.raises(ObservabilitySettingsError, match="room id"):
        check_settings(app)


def test_in_production_a_backend_without_its_dsn_stops_the_start(make_app):
    app = _production(make_app(start=False, OBSERVABILITY_BACKEND="glitchtip"))
    with pytest.raises(ObservabilitySettingsError, match="OBSERVABILITY_DSN"):
        check_settings(app)


def test_in_production_a_channel_without_its_credentials_stops_the_start(make_app):
    app = _production(
        make_app(
            start=False,
            OBSERVABILITY_ALERT_CHANNELS=["matrix", "telegram"],
            OBSERVABILITY_MATRIX_HOMESERVER="https://matrix.org",
        )
    )
    with pytest.raises(ObservabilitySettingsError) as refused:
        check_settings(app)
    assert "OBSERVABILITY_MATRIX_ROOM_ID and OBSERVABILITY_MATRIX_TOKEN" in str(
        refused.value
    )
    assert "OBSERVABILITY_TELEGRAM_BOT_TOKEN" in str(refused.value)


def test_elsewhere_it_is_a_warning(make_app, caplog):
    app = make_app(
        start=False,
        OBSERVABILITY_BACKEND="email",
        OBSERVABILITY_ALERT_CHANNELS=["email"],
    )
    with caplog.at_level(logging.WARNING):
        check_settings(app)
    assert "email needs OBSERVABILITY_EMAIL_TO" in caplog.text


def test_a_complete_setup_says_nothing(make_app, caplog):
    app = _production(
        make_app(
            start=False,
            OBSERVABILITY_BACKEND="glitchtip",
            OBSERVABILITY_DSN=DSN,
            OBSERVABILITY_ALERT_CHANNELS=["email", "matrix"],
            OBSERVABILITY_EMAIL_TO=["ops@example.org"],
            OBSERVABILITY_MATRIX_HOMESERVER="https://matrix.org",
            OBSERVABILITY_MATRIX_ROOM_ID="!abc:matrix.org",
            OBSERVABILITY_MATRIX_TOKEN="syt_x",
        )
    )
    with caplog.at_level(logging.WARNING):
        check_settings(app)
    assert settings.missing(app) == {}
    assert caplog.text == ""


def test_the_environment_follows_the_profile_unless_set(make_app):
    app = make_app(start=False)
    assert settings.environment(app) == "testing"
    app.config.update(TESTING=False, DEBUG=True)
    assert settings.environment(app) == "development"
    app.config["DEBUG"] = False
    assert settings.environment(app) == "production"
    app.config["OBSERVABILITY_ENVIRONMENT"] = "staging"
    assert settings.environment(app) == "staging"


def test_the_release_is_the_product_and_its_version_unless_set(make_app, monkeypatch):
    monkeypatch.setenv("SPLENT_APP", "uvlhub_splent")
    monkeypatch.setattr(
        "splent_framework.configuration.configuration.get_app_version", lambda: "3.0.0"
    )
    app = make_app(start=False)
    assert settings.release(app) == "uvlhub_splent@3.0.0"
    app.config["OBSERVABILITY_RELEASE"] = "v3"
    assert settings.release(app) == "v3"


def test_the_prefix_names_the_site_and_the_environment(make_app):
    assert settings.prefix(make_app(start=False)) == "[hub testing]"
