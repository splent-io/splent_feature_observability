"""
CLI commands contributed by splent_feature_observability.

These commands are auto-discovered by the framework and exposed in the
SPLENT CLI under the ``feature:observability`` group.

Usage::

    splent feature:observability hello
"""

import click


@click.command("hello")
def hello():
    """An example command. Replace it with your own."""
    click.echo("  Hello from splent_feature_observability!")


cli_commands = [hello]
