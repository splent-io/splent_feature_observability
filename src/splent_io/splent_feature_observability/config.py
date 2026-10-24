"""observability feature configuration.

Reads the OBSERVABILITY_* variables into app.config, with the defaults of
[tool.splent.config] in pyproject.toml. [tool.splent.config_schema] there
declares each one's type and range, and the framework resolves them right
after inject_config (default < product < environment), so a value of the
wrong type (a sample rate of 2) stops the start, naming the key.
settings.check_settings then refuses the combinations no product means,
when the feature starts.

To regenerate from source code: splent feature:inject-config splent_feature_observability
"""

import os


def _list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if raw is None:
        return list(default)
    return [part.strip() for part in raw.split(",") if part.strip()]


def inject_config(app):
    # setdefault: respect anything the product/.env already set; only fill gaps.
    defaults = {
        "OBSERVABILITY_BACKEND": os.getenv("OBSERVABILITY_BACKEND", "none"),
        "OBSERVABILITY_DSN": os.getenv("OBSERVABILITY_DSN", ""),
        "OBSERVABILITY_ENVIRONMENT": os.getenv("OBSERVABILITY_ENVIRONMENT", ""),
        "OBSERVABILITY_RELEASE": os.getenv("OBSERVABILITY_RELEASE", ""),
        "OBSERVABILITY_SAMPLE_RATE": os.getenv("OBSERVABILITY_SAMPLE_RATE", 1.0),
        "OBSERVABILITY_TRACES_SAMPLE_RATE": os.getenv(
            "OBSERVABILITY_TRACES_SAMPLE_RATE", 0.0
        ),
        "OBSERVABILITY_ALERT_CHANNELS": _list("OBSERVABILITY_ALERT_CHANNELS", []),
        "OBSERVABILITY_ALERT_ON": _list(
            "OBSERVABILITY_ALERT_ON", ["errors", "readiness", "degraded"]
        ),
        "OBSERVABILITY_ALERT_DEDUP_MINUTES": os.getenv(
            "OBSERVABILITY_ALERT_DEDUP_MINUTES", 60
        ),
        "OBSERVABILITY_READINESS_GRACE_SECONDS": os.getenv(
            "OBSERVABILITY_READINESS_GRACE_SECONDS", 60
        ),
        "OBSERVABILITY_EMAIL_TO": _list("OBSERVABILITY_EMAIL_TO", []),
        "OBSERVABILITY_MATRIX_HOMESERVER": os.getenv(
            "OBSERVABILITY_MATRIX_HOMESERVER", ""
        ),
        "OBSERVABILITY_MATRIX_ROOM_ID": os.getenv("OBSERVABILITY_MATRIX_ROOM_ID", ""),
        "OBSERVABILITY_MATRIX_TOKEN": os.getenv("OBSERVABILITY_MATRIX_TOKEN", ""),
        "OBSERVABILITY_TELEGRAM_BOT_TOKEN": os.getenv(
            "OBSERVABILITY_TELEGRAM_BOT_TOKEN", ""
        ),
        "OBSERVABILITY_TELEGRAM_CHAT_ID": os.getenv(
            "OBSERVABILITY_TELEGRAM_CHAT_ID", ""
        ),
        "OBSERVABILITY_HTTP_TIMEOUT": os.getenv("OBSERVABILITY_HTTP_TIMEOUT", 5),
        "OBSERVABILITY_STATE_DIR": os.getenv("OBSERVABILITY_STATE_DIR", ""),
    }
    for key, value in defaults.items():
        app.config.setdefault(key, value)
