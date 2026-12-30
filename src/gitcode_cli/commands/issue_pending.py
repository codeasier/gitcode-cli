"""Recognize gh issue operations without a verified GitCode equivalent."""

from __future__ import annotations

from typing import Any, NoReturn

import click

from ..helptext import GCSectionGroup, set_gc_help


def _pending_gh_compat(name: str) -> NoReturn:
    ctx = click.get_current_context()
    raise click.ClickException(
        f"{ctx.command_path}: {name} is not supported. No verified GitCode operation is available; no request sent."
    )


def _reject_option(ctx: click.Context, param: click.Parameter, value: Any) -> None:
    if not ctx.resilient_parsing and value is not None and value is not False:
        if isinstance(param, click.Option):
            click.echo(f"Unavailable option: {param.opts[-1]}", err=True)
        _pending_gh_compat("issue option")


def pending_options(*flags: str):
    """A leading ! marks a boolean switch. Reject before reading files or issuing writes."""

    def decorate(func):
        for flag in reversed(flags):
            func = click.option(
                *flag.lstrip("!").split(),
                is_flag=flag.startswith("!"),
                callback=_reject_option,
                expose_value=False,
                help="Unavailable: no verified GitCode equivalent.",
            )(func)
        return func

    return decorate


def _reject_command(**_kwargs: Any) -> NoReturn:
    _pending_gh_compat("issue operation")


def register_pending_commands(group: click.Group) -> None:
    repo = "-R --repo"
    formatting = ("--json", "-q --jq", "-t --template")
    body = ("--attach", "-b --body", "-F --body-file", "--name")
    target = "{<number> | <url>}"
    artifact_target = "{<issue> <artifact-number> | <artifact-url>}"
    unavailable = "Unavailable: no verified GitCode API. No request is sent."
    summaries = {
        "lock": "Lock issue conversation",
        "unlock": "Unlock issue conversation",
        "pin": "Pin an issue",
        "unpin": "Unpin an issue",
        "transfer": "Transfer issue to another repository",
    }

    def register(parent: click.Group, name: str, usage: str, *flags: str) -> None:
        params: list[click.Parameter] = [click.Argument(["targets"], nargs=-1, required=True)]
        for flag in (repo, *flags):
            params.append(click.Option(flag.lstrip("!").split(), is_flag=flag.startswith("!")))
        command = parent.command(name, params=params, help=unavailable)(_reject_command)
        if parent is group:
            command.short_help = summaries[name] + " (unavailable)"
        prefix = "gc issue" if parent is group else "gc issue artifact"
        set_gc_help(command, gc_usage=f"{prefix} {name} {usage} [flags]")

    register(group, "lock", target, "-r --reason")
    for name in ("unlock", "pin", "unpin"):
        register(group, name, target)
    register(group, "transfer", f"{target} <destination-repo>")

    @group.group("artifact", cls=GCSectionGroup, help=f"Manage issue artifacts. {unavailable}")
    def artifact() -> None:
        pass

    artifact.short_help = "Manage issue artifacts (unavailable)"

    register(artifact, "create", f"{target} [<file>[#<name>] | <url>]...", *body, "--type")
    register(artifact, "edit", artifact_target, *body, "--restore-version")
    register(artifact, "view", artifact_target, *formatting, "--version", "!-w --web")
    register(artifact, "list", target, *formatting, "-L --limit", "--type")
    register(artifact, "delete", "{<issue> <artifact-number>... | <artifact-url>...}", "!--yes")
    register(
        artifact,
        "download",
        "{<issue> [<artifact-number>...] | <artifact-url>...}",
        "!--clobber",
        "-D --dir",
        "-O --output",
        "!--skip-existing",
        "--version",
    )
