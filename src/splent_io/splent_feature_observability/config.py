"""observability feature configuration.

[tool.splent.config_schema] in pyproject.toml declares every
OBSERVABILITY_* key, its type and range, and the framework resolves each
one into app.config, typed, right after inject_config: the default, the
product's [tool.splent.config], then the environment. A value of the wrong
type (a sample rate of 2) stops the start, naming the key.
settings.check_settings then refuses the combinations no product means,
when the feature starts.
"""


def inject_config(app):
    """Nothing to derive: the framework resolves every declared key."""
