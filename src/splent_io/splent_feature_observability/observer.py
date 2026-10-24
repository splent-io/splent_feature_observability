"""What the feature watches in one app, and what it does about it.

started at init_feature, kept in ``app.extensions["splent_observability"]``:

- **Unhandled errors.** Flask's ``got_request_exception``: the backend has
  them already (the SDK, or the email handler on the ERROR line Flask logs),
  and the channels get an alert per kind of error per window, with where it
  was raised and the request's endpoint and id. With the email backend the
  email channel is left out of these, since the backend's mail is the alert.
- **Readiness.** The framework's readiness listener, told after every
  /readyz probe (the container's healthcheck) which checks failed. A check
  that has failed for OBSERVABILITY_READINESS_GRACE_SECONDS is alerted on,
  again once per window while it fails, and its recovery is told when its
  failure was.
- **Degraded services.** The framework's degradation reporter: what a
  feature says with ``report_degraded`` goes to the backend as a warning and
  to the channels once per window per feature and message.

OBSERVABILITY_ALERT_ON turns each of the three off for the channels.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from flask import got_request_exception

from splent_framework.health import register_readiness_listener
from splent_framework.observability import register_degradation_reporter, request_id

from splent_io.splent_feature_observability import settings
from splent_io.splent_feature_observability.alerts import (
    ERROR,
    INFO,
    WARNING,
    Alert,
    AlertState,
    Dispatcher,
)
from splent_io.splent_feature_observability.backends import (
    EmailBackend,
    NoBackend,
    build_backend,
    describe_request,
    fingerprint,
    location,
    state_directory,
    stop_email_reports,
)
from splent_io.splent_feature_observability.channels import (
    EmailChannel,
    build_channels,
)
from splent_io.splent_feature_observability.scrub import scrub_text

logger = logging.getLogger(__name__)

EXTENSION = "splent_observability"
NAME = "observability"


@dataclass
class Observer:
    app: object
    backend: object
    dispatcher: Dispatcher
    state: AlertState
    alert_channels: tuple = ()
    alert_on: frozenset = field(default_factory=frozenset)
    window: float = 3600
    grace: float = 60

    # ── unhandled errors ────────────────────────────────────────────────

    def on_exception(self, exc) -> None:
        if "errors" not in self.alert_on or not self.alert_channels:
            return
        key = f"error:{fingerprint(exc)}"
        held = self.state.throttle(key, self.window)
        if held is None:
            return
        lines = []
        if where := location(exc):
            lines.append(f"Raised in {where[0]}:{where[1]}, in {where[2]}.")
        lines.extend(describe_request())
        lines.append(f"Release {settings.release(self.app)}.")
        channels = self.alert_channels
        if isinstance(self.backend, EmailBackend):
            channels = tuple(name for name in channels if name != "email")
        self.dispatcher.submit(
            Alert(
                key=key,
                title=f"Unhandled {type(exc).__name__}: {scrub_text(exc, 160)}",
                text="\n".join(lines),
                held=held,
                channels=channels,
            )
        )

    # ── readiness ───────────────────────────────────────────────────────

    def on_probe(self, failed) -> None:
        if "readiness" not in self.alert_on or not self.alert_channels:
            return
        now = time.time()
        for name in failed:
            since = self.state.failing(name, now)
            if now - since < self.grace:
                continue
            held = self.state.throttle(f"readiness:{name}", self.window, now)
            if held is None:
                continue
            self.state.alerted(name)
            self.dispatcher.submit(
                Alert(
                    key=f"readiness:{name}",
                    title=f"Not ready: the {name} check fails",
                    text=f"Failing since {_when(since)}. /readyz answers 503.",
                    held=held,
                    channels=self.alert_channels,
                )
            )
        for entry in self.state.recovered(failed):
            self.state.forget(f"readiness:{entry['name']}")
            if not entry.get("alerted"):
                continue
            self.dispatcher.submit(
                Alert(
                    key=f"recovered:{entry['name']}",
                    title=f"Ready again: the {entry['name']} check passes",
                    text=f"It had failed since {_when(entry['since'])}.",
                    severity=INFO,
                    channels=self.alert_channels,
                )
            )

    # ── degraded services ───────────────────────────────────────────────

    def on_degraded(self, report) -> None:
        try:
            self.backend.report_degraded(report)
        except Exception:
            logger.warning(
                "observability: the backend refused a report.", exc_info=True
            )
        if "degraded" not in self.alert_on or not self.alert_channels:
            return
        key = f"degraded:{report.feature}:{report.message}"
        held = self.state.throttle(key, self.window)
        if held is None:
            return
        lines = [scrub_text(report.message)]
        if report.exc is not None:
            lines.append(f"{type(report.exc).__name__}: {scrub_text(report.exc, 300)}")
        if report.request_id:
            lines.append(f"Request {report.request_id}.")
        self.dispatcher.submit(
            Alert(
                key=key,
                title=f"Degraded: {report.feature}",
                text="\n".join(lines),
                severity=WARNING,
                held=held,
                channels=self.alert_channels,
            )
        )

    # ── for the commands and the templates ─────────────────────────────

    def test(self) -> dict:
        """Send a test alert to every channel now. For each, None when it
        went, or why it did not."""
        alert = Alert(
            key=f"test:{time.time()}",
            title="Test alert",
            text=(
                "splent feature:observability test sent this. If you read it, "
                "alerts reach this channel."
            ),
            severity=INFO,
        )
        return self.dispatcher.deliver(alert)

    def reference(self) -> str:
        """What a person quotes when they report an error page: the event id
        the backend gave it, else the request id."""
        try:
            given = self.backend.last_reference()
        except Exception:
            given = ""
        return given or request_id()


def _when(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _on_exception(sender, exception, **extra):
    observer = sender.extensions.get(EXTENSION)
    if observer is not None:
        try:
            observer.on_exception(exception)
        except Exception:
            logger.warning(
                "observability: an error could not be alerted on.", exc_info=True
            )


def start(app) -> Observer:
    """Watch ``app`` as its OBSERVABILITY_* settings say."""
    settings.check_settings(app)
    config = app.config
    prefix = settings.prefix(app)
    alert_channels = tuple(config.get("OBSERVABILITY_ALERT_CHANNELS") or ())
    channels = build_channels(config, alert_channels, prefix)
    if config.get("OBSERVABILITY_BACKEND") == "email" and config.get(
        "OBSERVABILITY_EMAIL_TO"
    ):
        channels["report"] = EmailChannel(config["OBSERVABILITY_EMAIL_TO"], prefix)
    dispatcher = Dispatcher(
        app,
        channels,
        prefix=prefix,
        sync=config.get("TASKS_MODE") == "sync",
    )
    state = AlertState(state_directory(app))
    minutes = config.get("OBSERVABILITY_ALERT_DEDUP_MINUTES") or 60
    stop_email_reports()
    backend = build_backend(app, dispatcher, state)
    try:
        backend.start(app)
    except ImportError:
        logger.warning(
            "observability: OBSERVABILITY_BACKEND is %s but the Sentry SDK is "
            "not installed (pip install 'sentry-sdk[flask]'), so errors go to "
            "the log only.",
            backend.name,
        )
        backend = NoBackend()
    observer = Observer(
        app=app,
        backend=backend,
        dispatcher=dispatcher,
        state=state,
        alert_channels=tuple(name for name in alert_channels if name in channels),
        alert_on=frozenset(config.get("OBSERVABILITY_ALERT_ON") or ()),
        window=minutes * 60,
        grace=config.get("OBSERVABILITY_READINESS_GRACE_SECONDS") or 0,
    )
    app.extensions[EXTENSION] = observer
    register_degradation_reporter(NAME, observer.on_degraded, app)
    register_readiness_listener(NAME, observer.on_probe, app)
    got_request_exception.connect(_on_exception, app)
    logger.info(
        "observability: errors to %s, alerts to %s.",
        backend.name,
        ", ".join(observer.alert_channels) or "nobody",
    )
    return observer


def observer_of(app) -> Observer | None:
    return app.extensions.get(EXTENSION)


__all__ = ["ERROR", "INFO", "WARNING", "Observer", "observer_of", "start"]
