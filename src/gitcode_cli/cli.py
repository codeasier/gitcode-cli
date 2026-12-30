from __future__ import annotations

import contextlib
import importlib.metadata
import sys
from typing import Any

import click
from click.shell_completion import get_completion_class

from . import __version__
from .commands.actions import pr_checks, run, workflow
from .commands.alias import alias_group, expand_root_args
from .commands.api import api_command
from .commands.auth import auth_group
from .commands.browse import browse_cmd
from .commands.compat import compat_group
from .commands.config import config_group
from .commands.discussion import discussion_group
from .commands.event import event_group
from .commands.extension import extension_group
from .commands.help import help_command, licenses, powershell_completion
from .commands.issue import issue_group
from .commands.keys import ssh_key_group
from .commands.label import label_group
from .commands.org import org_group
from .commands.pr import pr_group
from .commands.preview import preview_group
from .commands.project import project_group
from .commands.release import release_group
from .commands.repo import repo_group
from .commands.ruleset import ruleset_group
from .commands.search import search_group
from .commands.setup import setup_group
from .commands.skill import skill_group
from .commands.status import status_cmd
from .config import get_token
from .context import AppContext
from .errors import AuthError, GCError
from .helptext import GCSectionGroup, set_gc_help
from .utils import safe_echo


def _configure_stdout_encoding() -> None:
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                if stream.isatty():
                    stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
                elif getattr(stream, "errors", None) not in {
                    "backslashreplace",
                    "ignore",
                    "namereplace",
                    "replace",
                    "xmlcharrefreplace",
                }:
                    # Keep the pipe's encoding. Backslash escapes such as \U... would corrupt JSON.
                    stream.reconfigure(errors="replace")  # type: ignore[attr-defined]


def _get_version() -> str:
    try:
        return importlib.metadata.version("pygitcode")
    except importlib.metadata.PackageNotFoundError:
        return __version__


class _GCMainGroup(GCSectionGroup):
    def resolve_command(self, ctx: click.Context, args: list[str]):
        return super().resolve_command(ctx, expand_root_args(ctx, args))

    def main(self, *args: Any, **kwargs: Any) -> Any:
        # Click may print help or usage errors before invoking the group callback.
        _configure_stdout_encoding()
        return super().main(*args, **kwargs)

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except GCError as exc:
            safe_echo(f"error: {exc}", err=True)
            ctx.exit(1)


@click.group(
    cls=_GCMainGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Work seamlessly with GitCode from the command line.",
)
@click.version_option(version=_get_version(), prog_name="gitcode")
@click.option("--repo", "repo_name", "-R", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("--token", hidden=True, help="Override authentication token.")
@click.pass_context
def main(ctx: click.Context, repo_name: str | None, token: str | None) -> None:
    ctx.ensure_object(dict)
    try:
        resolved_token = token or get_token()
    except AuthError:
        if ctx.invoked_subcommand not in {"auth", "version", "completion", "compat", "config", "setup"}:
            raise
        resolved_token = None
    except GCError:
        resolved_token = token
    ctx.obj["app"] = AppContext(token=resolved_token or "", repo=repo_name)


set_gc_help(
    main,
    gc_usage="gc <command> <subcommand> [flags]",
    gc_command_sections=[
        ("CORE COMMANDS", ["auth", "browse", "issue", "pr", "project", "repo", "release"]),
        ("DISCOVERY AND COMMUNITY COMMANDS", ["search", "label", "org", "discussion"]),
        ("AUTOMATION COMMANDS", ["event", "run", "skill", "workflow"]),
        ("ALIAS COMMANDS", ["co"]),
        (
            "ADDITIONAL COMMANDS",
            [
                "alias",
                "api",
                "compat",
                "completion",
                "config",
                "extension",
                "help",
                "licenses",
                "preview",
                "ruleset",
                "setup",
                "ssh-key",
                "status",
                "version",
            ],
        ),
    ],
    gc_examples=[
        "gc issue create",
        "gc pr list -R owner/repo",
        "gc repo view owner/repo",
        "gc auth login",
        "gc compat report --stdout",
    ],
    gc_learn_more=[
        "Use `gc <command> <subcommand> --help` for more information about a command.",
        "Use `gc help reference` to list commands or `gc help --help` to find help topics.",
    ],
)


auth_group.short_help = "Authenticate gc with GitCode"  # type: ignore[attr-defined]
issue_group.short_help = "Manage issues"  # type: ignore[attr-defined]
pr_group.short_help = "Manage pull requests"  # type: ignore[attr-defined]
repo_group.short_help = "Manage repositories"  # type: ignore[attr-defined]
release_group.short_help = "Manage releases"
alias_group.short_help = "Create command shortcuts"
config_group.short_help = "Manage configuration for gc"
extension_group.short_help = "Manage gc extensions"
event_group.short_help = "Listen to GitCode events (preview)"
project_group.short_help = "Work with GitCode organization dashboards"
preview_group.short_help = "Execute previews for gc features"
ruleset_group.short_help = "View repository branch protection rules"
skill_group.short_help = "Install and manage agent skills (preview)"
status_cmd.short_help = "Show your GitCode work across repositories"
compat_group.short_help = "Inspect gc ↔ gh compatibility"  # type: ignore[attr-defined]
setup_group.short_help = "Configure optional gc integrations"  # type: ignore[attr-defined]


@main.command("version", short_help="Show gc version", help="Show gc version.")  # type: ignore[attr-defined]
def version_command() -> None:
    safe_echo(f"gitcode version {_get_version()}")


@main.command("completion", short_help="Generate shell completion scripts", help="Generate shell completion scripts.")  # type: ignore[attr-defined]
@click.option(
    "-s", "--shell", "shell_option", type=click.Choice(["bash", "zsh", "fish", "powershell"]), help="Shell type."
)
@click.argument("shell", required=False, type=click.Choice(["bash", "zsh", "fish", "powershell"]))
@click.pass_context
def completion_command(ctx: click.Context, shell: str | None, shell_option: str | None) -> None:
    if (shell is None) == (shell_option is None):
        raise click.UsageError("Specify one shell, e.g. gc completion -s zsh.")
    shell = shell or shell_option
    assert shell is not None
    if shell == "powershell":
        safe_echo(powershell_completion(ctx.find_root()))
        return
    comp_class = get_completion_class(shell)
    if comp_class is None:
        raise click.ClickException(f"Shell completion not supported for: {shell}")
    prog = "gitcode" if ctx.find_root().info_name == "gitcode" else "gc"
    comp = comp_class(main, {}, prog, f"_{prog.upper()}_COMPLETE")
    safe_echo(comp.source())


main.add_command(alias_group)
main.add_command(browse_cmd)
main.add_command(config_group)
main.add_command(status_cmd)
main.add_command(preview_group)
main.add_command(project_group)
main.add_command(event_group)
main.add_command(skill_group)
main.add_command(extension_group)
main.add_command(extension_group, name="ext")
main.add_command(extension_group, name="extensions")
main.add_command(help_command)
main.add_command(licenses)
main.add_command(ruleset_group)
main.add_command(ssh_key_group)
main.add_command(auth_group)  # type: ignore[attr-defined]
main.add_command(issue_group)  # type: ignore[attr-defined]
pr_group.add_command(pr_checks)  # type: ignore[attr-defined]
main.add_command(pr_group)  # type: ignore[attr-defined]
main.add_command(pr_group.commands["checkout"], name="co")
main.add_command(repo_group)  # type: ignore[attr-defined]
main.add_command(release_group)
main.add_command(run)  # type: ignore[attr-defined]
main.add_command(workflow)  # type: ignore[attr-defined]
main.add_command(api_command)  # type: ignore[attr-defined]
main.add_command(search_group)  # type: ignore[attr-defined]
main.add_command(label_group)  # type: ignore[attr-defined]
main.add_command(org_group)  # type: ignore[attr-defined]
main.add_command(discussion_group)  # type: ignore[attr-defined]
main.add_command(compat_group)  # type: ignore[attr-defined]
main.add_command(setup_group)  # type: ignore[attr-defined]


def _group_repo(ctx: click.Context, _param: click.Parameter, value: str | None) -> None:
    if value is not None and not ctx.resilient_parsing:
        if not value.strip() or ctx.obj["app"].repo not in (None, value):
            raise click.UsageError("Missing or conflicting repository target.")
        ctx.obj["app"].repo = value


def _add_repo_selector(group: click.Group) -> None:
    for param in group.params:
        if isinstance(param, click.Option) and "--repo" in param.opts:
            param.hidden = False
            param.help = "Select another repository using the [HOST/]OWNER/REPO format."
            return
    group.params.append(
        click.Option(
            ["-R", "--repo"],
            expose_value=False,
            callback=_group_repo,
            help="Select another repository using the [HOST/]OWNER/REPO format.",
        )
    )


for _group in (issue_group, pr_group, run, workflow, discussion_group):
    _add_repo_selector(_group)
if isinstance(_artifact := issue_group.commands.get("artifact"), click.Group):
    _add_repo_selector(_artifact)


if __name__ == "__main__":  # pragma: no cover
    main()  # type: ignore[call-issue]
