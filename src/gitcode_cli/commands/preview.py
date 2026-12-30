"""Offline demonstrations of the CLI's interactive prompts."""

from __future__ import annotations

import click

from ..helptext import GCSectionGroup

PROMPTS = ("select", "input", "password", "confirm", "confirm-deletion")


@click.group("preview", cls=GCSectionGroup, help="Preview local CLI interactions.")
def preview_group() -> None:
    pass


@preview_group.command("prompter", help="Try one or all supported prompts with sample data. Nothing is saved.")
@click.argument("prompt_type", type=click.Choice(PROMPTS), required=False)
def prompter(prompt_type: str | None) -> None:
    for kind in (prompt_type,) if prompt_type else PROMPTS:
        if kind == "select":
            click.prompt("Select a color", type=click.Choice(["red", "green", "blue"]))
        elif kind == "input":
            click.prompt("Sample project name")
        elif kind == "password":
            click.prompt("Enter dummy text only (hidden)", hide_input=True)
        elif kind == "confirm":
            click.confirm("Continue with the example?")
        else:
            value = click.prompt("Type sample/demo to simulate deletion")
            click.echo("Confirmed" if value == "sample/demo" else "Cancelled")
