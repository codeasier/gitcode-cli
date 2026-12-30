"""Read-only help traversal. Never dispatch a user-supplied topic as argv."""

from __future__ import annotations

from collections.abc import Iterator
from importlib import metadata
from pathlib import Path

import click

from ..helptext import GCSectionCommand
from ..utils import safe_echo

TOPICS = {
    "accessibility": "Redirect output to a file, or use --json and --jq to select fields for screen readers.",
    "actions": "Use gc workflow list, gc run list, gc run view, and gc pr checks to inspect GitCode Actions.",
    "environment": (
        "GC_TOKEN overrides the saved GitCode token. Do not include it in logs.\n"
        "Use -R [HOST/]OWNER/REPO to select a repository. Set EDITOR or VISUAL for text editing.\n"
        "The optional gh proxy uses GC_GH_TARGET, GC_GITCODE_HOSTS and GC_REAL_GH."
    ),
    "exit-codes": "0: success. 1: command or API failure. 2: invalid usage. See each command for other exit codes.",
    "formatting": (
        "Select comma-separated fields with --json; use --jq for jq or --template for a Go template subset.\n"
        "  gc issue list --json number,title --jq '.[].title'\n"
        "  gc pr list --json number --template '{{range .}}{{.number}}{{\"\\n\"}}{{end}}'"
    ),
    "mintty": "If interactive prompts fail in Git Bash on Windows, use Windows Terminal or pass explicit flags.",
    "telemetry": "gc does not collect usage telemetry. Network commands send requests to GitCode.",
}


def walk_commands(ctx: click.Context, path: str = "gc") -> Iterator[tuple[str, click.Context]]:
    yield path, ctx
    if isinstance(ctx.command, click.Group):
        for name, command in sorted(ctx.command.commands.items()):
            if not command.hidden:
                yield from walk_commands(click.Context(command, parent=ctx, info_name=name), f"{path} {name}")


@click.command("help", cls=GCSectionCommand, short_help="Show command help or a help topic")
@click.argument("topic", nargs=-1)
@click.pass_context
def help_command(ctx: click.Context, topic: tuple[str, ...]) -> None:
    """Show command help. Topics: accessibility, actions, environment, exit-codes,
    formatting, mintty, reference, telemetry.
    """
    current = ctx.find_root()
    if topic == ("reference",):
        for path, child in walk_commands(current):
            safe_echo(f"{path}: {child.command.get_short_help_str(limit=120)}")
        return
    if len(topic) == 1 and topic[0] in TOPICS:
        safe_echo(TOPICS[topic[0]])
        return
    for name in topic:
        group = current.command
        command = group.commands.get(name) if isinstance(group, click.Group) else None
        if command is None or command.hidden:
            raise click.UsageError("Unknown help topic. See 'gc help reference'.")
        current = click.Context(command, parent=current, info_name=name, **command.context_settings)
    safe_echo(current.get_help())


@click.command("licenses", cls=GCSectionCommand, short_help="View third-party license information")
def licenses() -> None:
    """Show licenses for gc's installed runtime dependencies."""
    for name in ("click", "httpx", "httpcore", "h11", "anyio", "certifi", "idna", "sniffio", "colorama"):
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        info = dist.metadata
        safe_echo(f"{name} {dist.version}: {info.get('License-Expression') or info.get('License') or 'see package'}")
        for file in dist.files or ():
            if ".dist-info/" in str(file) and file.name.upper().startswith(("LICENSE", "COPYING")):
                safe_echo(Path(file.locate()).read_text(encoding="utf-8", errors="replace"))


def powershell_completion(root: click.Context) -> str:
    """Complete known commands and flags without evaluating any input text."""
    rows = []
    for path, ctx in walk_commands(root):
        command = ctx.command
        words = (
            [name for name, child in command.commands.items() if not child.hidden]
            if isinstance(command, click.Group)
            else []
        )
        for param in command.get_params(ctx):
            if isinstance(param, click.Option) and not param.hidden:
                words.extend([*param.opts, *param.secondary_opts])
        rows.append(f"    '{path}' = '{' '.join(words)}'")
    return (
        "Register-ArgumentCompleter -Native -CommandName gc,gitcode -ScriptBlock {\n"
        "  param($wordToComplete, $commandAst, $cursorPosition)\n"
        "  $commands = @{\n" + "\n".join(rows) + "\n  }\n"
        "  $path = 'gc'\n"
        "  foreach ($part in ($commandAst.CommandElements | Select-Object -Skip 1)) {\n"
        "    if ($part.Extent.EndOffset -ge $cursorPosition) { break }\n"
        "    $next = $path + ' ' + $part.Extent.Text\n"
        "    if ($commands.ContainsKey($next)) { $path = $next }\n"
        "  }\n"
        "  $commands[$path].Split(' ') | Where-Object { $_.StartsWith($wordToComplete) }\n}"
    )
