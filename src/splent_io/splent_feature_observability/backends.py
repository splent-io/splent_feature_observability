"""Where the errors go: GlitchTip or Sentry, a mailbox, or the log alone.

Every backend gets the same errors: an exception no handler caught in a
request, and every line logged at ERROR or above (a task that failed, a
page that could not be drawn, ``logger.exception`` anywhere). It also gets
what features report with ``report_degraded``, as warnings.

**glitchtip** and **sentry** are one backend: the Sentry SDK, pointed at
OBSERVABILITY_DSN, with its Flask integration (the unhandled exceptions,
with the request's endpoint as the transaction) and its logging one (the
ERROR lines). It is told to send no personal data, no local variables and
no request body, and every event goes through scrub.scrub_event first.
Each request is tagged with its request id and the id of the account
signed in, never its address.

**email** sends one mail per kind of error (the same exception at the same
place, or the same log line) to OBSERVABILITY_EMAIL_TO, at most once per
OBSERVABILITY_ALERT_DEDUP_MINUTES, saying how many were held back: the
type, the message, where, the request's endpoint and id, and the
traceback, all scrubbed. Degraded reports are left to the alert channels.

**none** leaves the errors in the log.
"""

import logging
import os
import threading
import traceback

from splent_io.splent_feature_observability.alerts import SENDER_THREAD, Alert
from splent_io.splent_feature_observability.scrub import (
    scrub_breadcrumb,
    scrub_event,
    scrub_text,
)

logger = logging.getLogger(__name__)

#: The loggers whose lines are never reported: this feature's own, so a
#: report that fails cannot report itself.
OWN_LOGGERS = ("splent_io.splent_feature_observability",)


def location(exc) -> tuple[str, int, str] | None:
    """Where ``exc`` was raised: the file (its last two parts), the line and
    the function, or None without a traceback."""
    frames = traceback.extract_tb(exc.__traceback__) if exc is not None else []
    if not frames:
        return None
    frame = frames[-1]
    parts = frame.filename.replace("\\", "/").split("/")
    return "/".join(parts[-2:]), frame.lineno or 0, frame.name


def fingerprint(exc) -> str:
    """What two occurrences of the same error share: its type and the
    function it was raised in. The line is left out, so the same bug keeps
    its fingerprint across a release that moves it."""
    where = location(exc)
    kind = f"{type(exc).__module__}.{type(exc).__qualname__}"
    return f"{kind}@{where[0]}:{where[2]}" if where else kind


def describe_request() -> list[str]:
    """The lines a report says about the request being served, if any."""
    from flask import has_request_context, request

    from splent_framework.observability import request_id

    if not has_request_context():
        return []
    lines = [
        f"Request: {request.method} {request.endpoint or 'no endpoint'}, "
        f"id {request_id()}"
    ]
    try:
        from flask_login import current_user

        if current_user and current_user.is_authenticated:
            lines.append(f"Account: {current_user.id}")
    except Exception:
        pass
    return lines


class NoBackend:
    name = "none"

    def start(self, app) -> None:
        pass

    def report_degraded(self, report) -> None:
        pass

    def last_reference(self) -> str:
        return ""


class SentryBackend:
    """GlitchTip or Sentry, through the Sentry SDK."""

    def __init__(self, name: str):
        self.name = name

    def start(self, app) -> None:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration

        from splent_io.splent_feature_observability import settings

        config = app.config
        sentry_sdk.init(
            dsn=config["OBSERVABILITY_DSN"],
            environment=settings.environment(app),
            release=settings.release(app),
            sample_rate=float(config.get("OBSERVABILITY_SAMPLE_RATE") or 0),
            traces_sample_rate=float(
                config.get("OBSERVABILITY_TRACES_SAMPLE_RATE") or 0
            ),
            send_default_pii=False,
            include_local_variables=False,
            max_request_body_size="never",
            before_send=scrub_event,
            before_send_transaction=scrub_event,
            before_breadcrumb=scrub_breadcrumb,
            integrations=[FlaskIntegration(transaction_style="endpoint")],
        )
        app.before_request(_tag_the_request)

    def report_degraded(self, report) -> None:
        import sentry_sdk

        with sentry_sdk.new_scope() as scope:
            scope.set_level("warning")
            scope.set_tag("feature", report.feature)
            scope.set_tag("degraded", "yes")
            scope.fingerprint = ["degraded", report.feature, report.message]
            if report.exc is not None:
                sentry_sdk.capture_exception(report.exc)
            else:
                sentry_sdk.capture_message(f"{report.feature}: {report.message}")

    def last_reference(self) -> str:
        import sentry_sdk

        return sentry_sdk.last_event_id() or ""


def _tag_the_request():
    import sentry_sdk
    from flask_login import current_user

    from splent_framework.observability import request_id

    sentry_sdk.set_tag("request_id", request_id())
    try:
        if current_user and current_user.is_authenticated:
            sentry_sdk.set_user({"id": str(current_user.id)})
    except Exception:
        pass


class EmailBackend:
    """One mail per kind of error, through the alert dispatcher."""

    name = "email"

    def __init__(self, dispatcher, state, window: float):
        self.dispatcher = dispatcher
        self.state = state
        self.window = window

    def start(self, app) -> None:
        _MAIL_HANDLER.backend = self
        root = logging.getLogger()
        if _MAIL_HANDLER not in root.handlers:
            if not root.handlers:
                # Nobody set the root logger up, so until now Python printed
                # its warnings to stderr itself (logging.lastResort). It stops
                # as soon as the root has any handler, this one included, and
                # the warnings of every feature vanished from the container's
                # log: UVLHub's Zenodo client explained for twelve days why it
                # could not publish, to nobody.
                root.addHandler(_CONSOLE_HANDLER)
            root.addHandler(_MAIL_HANDLER)

    def report_degraded(self, report) -> None:
        pass

    def last_reference(self) -> str:
        return ""

    def report(self, record: logging.LogRecord) -> None:
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None:
            key = f"report:{fingerprint(exc)}"
            title = f"{type(exc).__name__}: {scrub_text(exc, 160)}"
        else:
            key = f"report:{record.name}:{record.pathname}:{record.lineno}"
            title = scrub_text(record.getMessage(), 160)
        held = self.state.throttle(key, self.window)
        if held is None:
            return
        lines = [f"Logged by {record.name} at {record.levelname}."]
        lines.append(f"Message: {scrub_text(record.getMessage())}")
        if exc is not None and (where := location(exc)):
            lines.append(f"Raised in {where[0]}:{where[1]}, in {where[2]}.")
        lines.extend(describe_request())
        if exc is not None:
            text = "".join(traceback.format_exception(exc))
            lines.extend(["", "Traceback:", scrub_text(text, 8000)])
        self.dispatcher.submit(
            Alert(
                key=key,
                title=f"Error: {title}",
                text="\n".join(lines),
                held=held,
                channels=("report",),
            )
        )


class _ErrorMailHandler(logging.Handler):
    """Hands every ERROR line of the process to the email backend of the
    app that started last. One per process, however many apps are built
    (the tests, a CLI command)."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.backend = None

    def emit(self, record: logging.LogRecord) -> None:
        backend = self.backend
        if backend is None:
            return
        if record.name.startswith(OWN_LOGGERS):
            return
        if threading.current_thread().name == SENDER_THREAD:
            return
        try:
            backend.report(record)
        except Exception:
            # Never raise from a log call. A warning, so it is not reported.
            logging.getLogger(__name__).warning(
                "observability: an error could not be reported by email.",
                exc_info=True,
            )


_MAIL_HANDLER = _ErrorMailHandler()


class _NotPrintedYet(logging.Filter):
    """Lets through a line no console handler of its own logger, or of one
    it passes through on the way to the root, has printed already: app.logger
    has one of its own (Flask's, or the framework's in debug)."""

    def filter(self, record: logging.LogRecord) -> bool:
        logger = logging.getLogger(record.name)
        while logger is not None and logger is not logging.root:
            for handler in logger.handlers:
                if isinstance(handler, logging.StreamHandler) and not isinstance(
                    handler, logging.FileHandler
                ):
                    return False
            if not logger.propagate:
                return False
            logger = logger.parent
        return True


def _console_handler() -> logging.Handler:
    handler = logging.StreamHandler()
    handler.setLevel(logging.WARNING)
    handler.setFormatter(
        logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    )
    handler.addFilter(_NotPrintedYet())
    return handler


# What prints the warnings of the root logger once _MAIL_HANDLER is on it.
_CONSOLE_HANDLER = _console_handler()


def build_backend(app, dispatcher, state):
    """The backend OBSERVABILITY_BACKEND names, when it has what it needs."""
    from splent_io.splent_feature_observability.settings import missing

    name = app.config.get("OBSERVABILITY_BACKEND") or "none"
    if name in missing(app):
        return NoBackend()
    if name in ("glitchtip", "sentry"):
        return SentryBackend(name)
    if name == "email":
        minutes = app.config.get("OBSERVABILITY_ALERT_DEDUP_MINUTES") or 60
        return EmailBackend(dispatcher, state, minutes * 60)
    return NoBackend()


def stop_email_reports() -> None:
    """Take the handler off the root logger (an app built without the email
    backend after one with it, as in the tests)."""
    _MAIL_HANDLER.backend = None


def state_directory(app) -> str:
    configured = str(app.config.get("OBSERVABILITY_STATE_DIR") or "").strip()
    if configured:
        return configured
    import tempfile

    product = os.getenv("SPLENT_APP") or app.import_name.split(".")[0]
    return os.path.join(tempfile.gettempdir(), f"splent-observability-{product}")
