"""The feature as the product (or the neutral app) starts it."""

from flask import render_template_string

from splent_framework.health import readiness_listeners
from splent_framework.observability import degradation_reporters
from splent_framework.services.service_locator import get_service_class


def test_it_watches_the_app(test_app):
    observer = test_app.extensions["splent_observability"]

    assert readiness_listeners(test_app)["observability"] == observer.on_probe
    assert degradation_reporters(test_app)["observability"] == observer.on_degraded
    assert get_service_class(test_app, "ObservabilityService")


def test_an_error_page_can_quote_a_reference(test_app):
    with test_app.test_request_context(headers={"X-Request-ID": "req-00000003"}):
        page = render_template_string("{{ error_reference() }}")

    assert page == "req-00000003"
