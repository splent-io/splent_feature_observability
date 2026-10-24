"""CLI commands contributed by splent_feature_observability.

Exposed under the ``feature:observability`` group::

    splent feature:observability status
    splent feature:observability test

``status`` says where the errors go and who the alerts reach, without a
credential. ``test`` sends a test alert through every channel and a test
error to the backend, at once, and exits with 1 when one did not go, so a
deployment checks its settings before it needs them.
"""

import click
from flask import current_app

from splent_io.splent_feature_observability import settings
from splent_io.splent_feature_observability.observer import observer_of


def _observer():
    observer = observer_of(current_app)
    if observer is None:
        raise click.ClickException("observability did not start in this app.")
    return observer


@click.command("status")
def status():
    """Where the errors go and who the alerts reach."""
    observer = _observer()
    config = current_app.config
    click.echo(f"  backend        {observer.backend.name}")
    chosen = config.get("OBSERVABILITY_BACKEND")
    if chosen != observer.backend.name:
        click.secho(f"                (the product chose {chosen})", fg="yellow")
    click.echo(f"  environment    {settings.environment(current_app)}")
    click.echo(f"  release        {settings.release(current_app)}")
    click.echo(f"  sample rate    {config.get('OBSERVABILITY_SAMPLE_RATE')}")
    click.echo(f"  traces         {config.get('OBSERVABILITY_TRACES_SAMPLE_RATE')}")
    click.echo(f"  alerts to      {', '.join(observer.alert_channels) or 'nobody'}")
    click.echo(f"  alerts on      {', '.join(sorted(observer.alert_on)) or 'nothing'}")
    for name, keys in settings.missing(current_app).items():
        click.secho(f"  {name:<14} needs {keys}", fg="red")


@click.command("test")
def test():
    """Send a test alert to every channel and a test error to the backend."""
    observer = _observer()
    failed = False
    if not observer.alert_channels:
        click.secho("  No alert channel is configured.", fg="yellow")
    for name, problem in observer.test().items():
        if problem is None:
            click.secho(f"  {name:<10} sent", fg="green")
        else:
            failed = True
            click.secho(f"  {name:<10} {problem}", fg="red")
    if observer.backend.name in settings.SENTRY_BACKENDS:
        import sentry_sdk

        event_id = sentry_sdk.capture_message(
            "splent feature:observability test: a test error", level="error"
        )
        sentry_sdk.flush(timeout=10)
        click.echo(f"  {observer.backend.name:<10} sent event {event_id}")
    if failed:
        raise SystemExit(1)


cli_commands = [status, test]
