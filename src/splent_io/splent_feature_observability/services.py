"""ObservabilityService, for the commands and for other features.

A feature that reports a service it depends on as degraded does not need
this: ``splent_framework.observability.report_degraded`` reaches the
observer without importing the feature, and does nothing without it.
"""

from flask import current_app

from splent_io.splent_feature_observability.alerts import ERROR, Alert
from splent_io.splent_feature_observability.observer import observer_of


class ObservabilityService:
    """What splent_feature_observability does for the app.

    init_feature registers this class, and other features reach it with
    service_proxy("ObservabilityService").
    """

    @staticmethod
    def observer():
        return observer_of(current_app)

    def alert(self, title: str, text: str = "", *, key: str = "", severity=ERROR):
        """Send an alert to the channels the product chose, once per window
        for the same ``key`` (the title when there is none)."""
        observer = self.observer()
        if observer is None or not observer.alert_channels:
            return False
        key = key or title
        held = observer.state.throttle(f"alert:{key}", observer.window)
        if held is None:
            return False
        observer.dispatcher.submit(
            Alert(
                key=key,
                title=title,
                text=text,
                severity=severity,
                held=held,
                channels=observer.alert_channels,
            )
        )
        return True

    def test(self) -> dict:
        """Send a test alert to every channel now, see Observer.test."""
        observer = self.observer()
        return observer.test() if observer is not None else {}

    @staticmethod
    def reference() -> str:
        """The reference of the error being shown, for the 500 page."""
        observer = observer_of(current_app)
        if observer is None:
            from splent_framework.observability import request_id

            return request_id()
        return observer.reference()
