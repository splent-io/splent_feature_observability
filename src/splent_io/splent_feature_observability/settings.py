"""The OBSERVABILITY_* settings a product means, and what they work out to.

The framework has typed every key by the time init_feature runs (the
schema in pyproject.toml). check_settings then refuses what no product
means, and is lenient where a product means it but has not set it up yet:

- A DSN that is not ``https://<key>@<host>/<project>`` stops the start
  anywhere.
- glitchtip or sentry without a DSN, the email backend or channel without
  an address, a Matrix or Telegram channel without its room, chat or token:
  in production they stop the start, since errors and alerts would go
  nowhere while the site looks watched. Elsewhere (a developer's machine,
  where the product declares the backend and only the deployment holds its
  credentials) they are a warning, and that backend or channel stays off.
"""

import logging
import os
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

SENTRY_BACKENDS = ("glitchtip", "sentry")


class ObservabilitySettingsError(Exception):
    """OBSERVABILITY_* settings no product means."""


def is_production(app) -> bool:
    return not app.config.get("DEBUG") and not app.config.get("TESTING")


def environment(app) -> str:
    """The environment the reports are filed under."""
    configured = str(app.config.get("OBSERVABILITY_ENVIRONMENT") or "").strip()
    if configured:
        return configured
    if app.config.get("TESTING"):
        return "testing"
    return "development" if app.config.get("DEBUG") else "production"


def release(app) -> str:
    """The release the reports are filed under: <product>@<version>."""
    configured = str(app.config.get("OBSERVABILITY_RELEASE") or "").strip()
    if configured:
        return configured
    from splent_framework.configuration.configuration import get_app_version

    product = os.getenv("SPLENT_APP") or app.import_name.split(".")[0]
    return f"{product}@{get_app_version()}"


def prefix(app) -> str:
    """What heads every alert and every mail: the site and the environment."""
    site = app.config.get("SITE_NAME") or os.getenv("SPLENT_APP") or app.import_name
    return f"[{site} {environment(app)}]"


def dsn_problem(dsn: str) -> str | None:
    """Why ``dsn`` is not a DSN, or None."""
    parts = urlsplit(dsn)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "it is not an http(s) address"
    if not parts.username:
        return "it has no key before the @"
    if not parts.path.strip("/"):
        return "it has no project after the host"
    return None


def missing(app) -> dict[str, str]:
    """What each backend or channel the product chose lacks, by its name."""
    config = app.config
    lacks = {}
    backend = config.get("OBSERVABILITY_BACKEND")
    if backend in SENTRY_BACKENDS and not config.get("OBSERVABILITY_DSN"):
        lacks[backend] = "OBSERVABILITY_DSN"
    channels = config.get("OBSERVABILITY_ALERT_CHANNELS") or []
    if (backend == "email" or "email" in channels) and not config.get(
        "OBSERVABILITY_EMAIL_TO"
    ):
        lacks["email"] = "OBSERVABILITY_EMAIL_TO"
    needs = {
        "matrix": (
            "OBSERVABILITY_MATRIX_HOMESERVER",
            "OBSERVABILITY_MATRIX_ROOM_ID",
            "OBSERVABILITY_MATRIX_TOKEN",
        ),
        "telegram": (
            "OBSERVABILITY_TELEGRAM_BOT_TOKEN",
            "OBSERVABILITY_TELEGRAM_CHAT_ID",
        ),
    }
    for name, keys in needs.items():
        if name in channels:
            unset = [key for key in keys if not config.get(key)]
            if unset:
                lacks[name] = " and ".join(unset)
    return lacks


def check_settings(app) -> None:
    """Stop the start on settings no product means (see the module)."""
    config = app.config
    dsn = str(config.get("OBSERVABILITY_DSN") or "").strip()
    if dsn and (problem := dsn_problem(dsn)):
        raise ObservabilitySettingsError(
            f"OBSERVABILITY_DSN is not a DSN: {problem}. Copy it from the "
            "project's settings in GlitchTip or Sentry."
        )
    room = str(config.get("OBSERVABILITY_MATRIX_ROOM_ID") or "").strip()
    if room and not (room.startswith("!") and ":" in room):
        raise ObservabilitySettingsError(
            "OBSERVABILITY_MATRIX_ROOM_ID is a room id, !<id>:<server>, not an "
            "alias or a name. Element shows it in the room's settings, under "
            "Advanced."
        )
    lacks = missing(app)
    if not lacks:
        return
    said = "; ".join(f"{name} needs {keys}" for name, keys in lacks.items())
    if is_production(app):
        raise ObservabilitySettingsError(
            f"observability cannot report where the product says: {said}. Set "
            "them in the deployment's .env."
        )
    logger.warning(
        "observability: %s. Until they are set, those stay off and errors "
        "go to the log only.",
        said,
    )
