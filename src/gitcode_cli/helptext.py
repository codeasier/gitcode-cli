from __future__ import annotations

import inspect
import textwrap
from typing import Any

import click

LEARN_MORE_LINES = [
    "Use `gc <command> <subcommand> --help` for more information about a command.",
    "See `gc help reference` for all commands and `gc help exit-codes` for exit status.",
]

# Shared wording for repeated options. A command-specific description always wins.
_COMMON_HELP = {
    "--add-assignee": "Assign a user by login.",
    "--add-label": "Add a label by name.",
    "--add-reviewer": "Request review from a user.",
    "--agent": "Select the target agent.",
    "--all": "Include all entries.",
    "--allow-hidden-dirs": "Include hidden directories.",
    "--archive": "Select a source archive format.",
    "--assignee": "Select a user by login.",
    "--attach": "Attach a file.",
    "--author": "Filter by author login.",
    "--base": "Select the base branch.",
    "--body": "Supply the body text.",
    "--body-file": "Read the body from a file or '-' for stdin.",
    "--branch": "Select a branch.",
    "--category": "Select a discussion category.",
    "--clobber": "Overwrite existing entries.",
    "--comment": "Provide a comment.",
    "--commit": "Select a commit by SHA.",
    "--commit-id": "Specify the commit SHA.",
    "--create-if-none": "Create a comment if no previous comment exists.",
    "--delete-last": "Delete your most recent comment.",
    "--dir": "Select the destination directory.",
    "--draft": "Select draft pull requests.",
    "--dry-run": "Preview the operation without applying changes.",
    "--edit-last": "Edit your most recent comment.",
    "--editor": "Open the text editor.",
    "--event": "Filter by triggering event.",
    "--fix": "Apply the requested fix.",
    "--force": "Force the operation.",
    "--from-local": "Use a local source directory.",
    "--head": "Select the source branch.",
    "--jq": "Filter JSON output using a jq expression.",
    "--json": "Output JSON using the selected fields.",
    "--label": "Select a label by name.",
    "--limit": "Maximum number of results.",
    "--milestone": "Select a milestone.",
    "--name": "Specify the name.",
    "--offset": "Skip this many entries.",
    "--order": "Choose the sort direction.",
    "--output": "Write output to this destination.",
    "--owner": "Select the owner.",
    "--page": "Page number to fetch.",
    "--path": "Specify the repository-relative path.",
    "--per-page": "Number of results per page.",
    "--reason": "Specify the reason.",
    "--remove-assignee": "Remove an assignee by login.",
    "--remove-label": "Remove a label by name.",
    "--remove-reviewer": "Remove a review request.",
    "--repo": "Select another repository using the [HOST/]OWNER/REPO format.",
    "--restore-version": "Restore a previous version.",
    "--scan-limit": "Maximum number of records to inspect.",
    "--scope": "Choose the scope.",
    "--search": "Filter results by search query.",
    "--skip-existing": "Skip files that already exist.",
    "--sort": "Select a sort field.",
    "--state": "Filter by state.",
    "--tag": "Select a tag.",
    "--template": "Format JSON output using a template; see gc help formatting.",
    "--title": "Specify the title.",
    "--type": "Select a type.",
    "--unpin": "Remove the pin.",
    "--version": "Select a version.",
    "--web": "Open in the web browser.",
    "--yes": "Skip confirmation.",
}


class GCSectionCommand(click.Command):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        return super().parse_args(ctx, _boolean_arguments(self, ctx, args))

    def get_help(self, ctx: click.Context) -> str:
        return _render_help(self, ctx)


def _boolean_arguments(command: click.Command, ctx: click.Context, args: list[str]) -> list[str]:
    """Translate gh boolean values without rewriting option operands or forwarded Git argv."""
    if not any(arg.endswith(("=true", "=false")) for arg in args):
        return args
    options = {
        name: param
        for param in command.params
        if isinstance(param, click.Option)
        for name in param.opts + param.secondary_opts
    }
    result: list[str] = []
    operands = 0
    seen: set[click.Option] = set()
    for index, original in enumerate(args):
        arg = original
        if operands:
            operands -= 1
        elif arg == "--" or (not ctx.allow_interspersed_args and not arg.startswith("-")):
            return result + args[index:]
        elif arg.startswith("-"):
            name, equals, value = arg.partition("=")
            option = options.get(name)
            if option is None:
                # Compact short options can consume the next token. Leave the remainder intact.
                return result + args[index:]
            if not option.is_flag:
                operands = option.nargs if not equals else 0
            elif option.is_bool_flag and value in {"true", "false"}:
                opposite = option.opts if name in option.secondary_opts else option.secondary_opts
                if value == "true":
                    arg = name
                elif opposite:
                    arg = opposite[0]
                elif option not in seen and not option.required and option.get_default(ctx) is False:
                    continue
            seen.add(option)
        result.append(arg)
    return result


class GCSectionGroup(click.Group):
    command_class = GCSectionCommand

    def get_help(self, ctx: click.Context) -> str:
        return _render_help(self, ctx)


def set_gc_help(command: click.Command, **metadata: Any) -> None:
    for key, value in metadata.items():
        setattr(command, key, value)


def _render_help(command: click.Command, ctx: click.Context) -> str:
    sections: list[str] = []
    help_text = _clean_text(command.help)
    if help_text:
        sections.append(help_text)

    sections.append("USAGE\n  " + _usage_line(command, ctx))

    if isinstance(command, click.Group):
        command_sections = _command_sections(command)
        for title, section_rows in command_sections:
            if section_rows:
                sections.append(_definition_section(title, section_rows))
    else:
        aliases = getattr(command, "gc_aliases", [])
        if aliases:
            parent_path = _display_command_path(ctx).rsplit(" ", 1)[0]
            sections.append("ALIASES\n" + "\n".join(f"  {parent_path} {alias}" for alias in aliases))

    flag_rows = _flag_rows(command, ctx)
    inherited_flag_rows = _inherited_flag_rows(command, ctx)
    if flag_rows:
        sections.append(_definition_section("FLAGS", flag_rows))
    if inherited_flag_rows:
        sections.append(_definition_section("INHERITED FLAGS", inherited_flag_rows))

    argument_help = getattr(command, "gc_arguments_help", None)
    if argument_help:
        sections.append(_argument_section(argument_help))

    json_fields = getattr(command, "gc_json_fields", None)
    if json_fields:
        sections.append(_wrapped_list_section("JSON FIELDS", json_fields))

    examples = getattr(command, "gc_examples", None)
    if examples:
        sections.append("EXAMPLES\n" + "\n".join(f"  $ {example}" for example in examples))

    learn_more = getattr(command, "gc_learn_more", LEARN_MORE_LINES)
    if learn_more:
        sections.append("LEARN MORE\n" + "\n".join(f"  {line}" for line in learn_more))

    return "\n\n".join(section.rstrip() for section in sections if section).rstrip() + "\n"


def _usage_line(command: click.Command, ctx: click.Context) -> str:
    usage_suffix = getattr(command, "gc_usage", None)
    if usage_suffix:
        return usage_suffix

    pieces = [_display_command_path(ctx)]
    if isinstance(command, click.Group):
        pieces.append("<command>")
        if ctx.parent is None:
            pieces.append("<subcommand>")
    else:
        for param in command.get_params(ctx):
            if isinstance(param, click.Argument):
                pieces.append(_argument_metavar(param, ctx))
    if any(isinstance(param, click.Option) and not param.hidden for param in command.get_params(ctx)):
        pieces.append("[flags]")
    return " ".join(piece for piece in pieces if piece)


def _display_command_path(ctx: click.Context) -> str:
    parts = []
    while ctx.parent is not None:
        parts.append(ctx.info_name or ctx.command.name or "")
        ctx = ctx.parent
    return " ".join(["gc", *reversed(parts)])


def _argument_metavar(param: click.Argument, ctx: click.Context) -> str:
    fallback = str(getattr(param, "metavar", None) or param.name or "")
    make_metavar = getattr(param, "make_metavar", None)
    if not callable(make_metavar):
        return fallback
    try:
        signature = inspect.signature(make_metavar)
    except (TypeError, ValueError):
        return fallback
    if signature.parameters:
        return str(make_metavar(ctx))
    return str(make_metavar())


def _command_sections(command: click.Group) -> list[tuple[str, list[tuple[str, str]]]]:
    configured = getattr(command, "gc_command_sections", None)
    if configured:
        sections: list[tuple[str, list[tuple[str, str]]]] = []
        for title, names in configured:
            section_rows: list[tuple[str, str]] = []
            for name in names:
                subcommand = command.get_command(click.Context(command), name)
                if subcommand is None or subcommand.hidden:
                    continue
                section_rows.append((f"{name}:", _command_summary(subcommand)))
            if section_rows:
                sections.append((title, section_rows))
        return sections

    seen: set[int] = set()
    rows: list[tuple[str, str]] = []
    for name in command.list_commands(click.Context(command)):
        subcommand = command.get_command(click.Context(command), name)
        if subcommand is None or subcommand.hidden or id(subcommand) in seen:
            continue
        seen.add(id(subcommand))
        rows.append((f"{name}:", _command_summary(subcommand)))
    return [("COMMANDS", rows)] if rows else []


def _command_summary(command: click.Command) -> str:
    return command.short_help or _first_line(command.help) or ""


def _flag_rows(command: click.Command, ctx: click.Context) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    inherited_option_names = _inherited_option_names(ctx)
    for param in command.get_params(ctx):
        if not isinstance(param, click.Option) or param.hidden:
            continue
        # A subcommand may repurpose an inherited short alias (auth login -h).
        # Keep the local flag visible if it adds its own spelling.
        if all(opt in inherited_option_names for opt in param.opts + param.secondary_opts):
            continue
        record = param.get_help_record(ctx)
        if record is None:
            continue
        label, description = record
        if not param.help:
            hint = next((_COMMON_HELP[name] for name in param.opts if name in _COMMON_HELP), "")
            description = f"{hint} {description}".strip()
        rows.append((label, description))
    return rows


def _inherited_flag_rows(command: click.Command, ctx: click.Context) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if ctx.parent is None:
        return rows
    if not isinstance(command, click.Group):
        for param in ctx.parent.command.get_params(ctx.parent):
            if not isinstance(param, click.Option) or param.hidden:
                continue
            if "--help" in param.opts or "-h" in param.opts:
                continue
            if "--version" in param.opts:
                continue
            record = param.get_help_record(ctx.parent)
            if record is None:
                continue
            rows.append(record)
    rows.append(("--help", "Show help for command"))
    return rows


def _inherited_option_names(ctx: click.Context) -> set[str]:
    if ctx.parent is None:
        return set()
    names: set[str] = set()
    for param in ctx.parent.command.get_params(ctx.parent):
        if not isinstance(param, click.Option) or param.hidden:
            continue
        if isinstance(ctx.command, click.Group) and "--help" not in param.opts:
            continue
        names.update(param.opts)
        names.update(param.secondary_opts)
    return names


def _definition_section(title: str, rows: list[tuple[str, str]]) -> str:
    width = max(len(left) for left, _ in rows) + 2
    body = "\n".join(f"  {left.ljust(width)}{right}".rstrip() for left, right in rows)
    return f"{title}\n{body}"


def _argument_section(argument_help: str | list[str]) -> str:
    if isinstance(argument_help, str):
        body = "\n".join(f"  {line}" for line in argument_help.splitlines())
    else:
        body = "\n".join(f"  {line}" for line in argument_help)
    return f"ARGUMENTS\n{body}"


def _wrapped_list_section(title: str, values: list[str]) -> str:
    body = textwrap.fill(
        ", ".join(values),
        width=78,
        initial_indent="  ",
        subsequent_indent="  ",
    )
    return f"{title}\n{body}"


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return textwrap.dedent(value).strip()


def _first_line(value: str | None) -> str:
    text = _clean_text(value)
    return text.splitlines()[0] if text else ""
