"""Local argv shortcuts. No shell evaluation or recursive dispatch."""

from __future__ import annotations

import json
import re
import shlex
import sys
import tempfile
from pathlib import Path

import click

from ..adapters.capabilities import unsupported
from ..helptext import GCSectionGroup
from ..utils import safe_echo
from .extension import _check_private, command_dir, installed_extension, storage_errors

_POSITION = re.compile(r"\$([1-9][0-9]*)")


def _load() -> dict[str, str]:
    path = command_dir() / "aliases.json"
    try:
        _check_private(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and all(isinstance(value, str) for value in data.values()):
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    raise click.ClickException("Cannot read local aliases.")


@storage_errors()
def _save(data: dict[str, str]) -> None:
    root = command_dir(create=True)
    with tempfile.TemporaryDirectory(dir=root) as stage:
        path = Path(stage) / "aliases.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        path.chmod(0o600)
        path.replace(root / path.name)


def _tokens(root: click.Group, expansion: str) -> list[str]:
    try:
        words = shlex.split(expansion)
    except ValueError:
        raise click.UsageError("Invalid quoting in alias.") from None
    if not words or words[0] not in root.commands or expansion.lstrip().startswith("!"):
        raise click.UsageError("Aliases must start with a built-in command; shell aliases are disabled.")
    return words


def expand_root_args(ctx: click.Context, args: list[str]) -> list[str]:
    """Call in root resolve_command after global options have been parsed."""
    root = ctx.command
    if not isinstance(root, click.Group) or not args or ctx.resilient_parsing or args[0].startswith("-"):
        return args
    if args[0] == "co":
        return args
    command = root.get_command(ctx, args[0])
    size = 1
    if command:
        if (
            not isinstance(command, click.Group)
            or len(args) < 2
            or args[1].startswith("-")
            or args[1] in command.commands
        ):
            return args
        size = 2
    expansion = _load().get(" ".join(args[:size]))
    if expansion is None:
        if not command and installed_extension(args[0]):
            return ["extension", "exec", *args]
        return args
    remaining = args[size:]
    used = 0

    def substitute(match: re.Match[str]) -> str:
        nonlocal used
        if len(match[1]) > 9 or int(match[1]) > len(remaining):
            raise click.UsageError(f"Missing argument for {match[0]}.")
        index = int(match[1])
        used = max(used, index)
        return remaining[index - 1]

    expanded = [_POSITION.sub(substitute, word) for word in _tokens(root, expansion)]
    return expanded + remaining[used:]


def _store(ctx: click.Context, updates: dict[str, str], clobber: bool) -> None:
    root = ctx.find_root().command
    assert isinstance(root, click.Group)
    aliases = _load()
    for name, expansion in updates.items():
        if not re.fullmatch(r"[\w-]+(?: [\w-]+)?", name) or any(word.startswith("-") for word in name.split()):
            raise click.UsageError("Expected a command name or 'group subcommand'.")
        first, _, second = name.partition(" ")
        parent = root.commands.get(first)
        if second and not isinstance(parent, click.Group):
            raise click.UsageError("Unknown alias command group.")
        if first == "co" or (isinstance(parent, click.Group) and second in parent.commands) or (parent and not second):
            raise click.UsageError("An alias cannot override a built-in command.")
        if name in aliases and not clobber:
            raise click.ClickException("Alias already exists; use --clobber to overwrite.")
        _tokens(root, expansion)
    _save({**aliases, **updates})


@click.group("alias", cls=GCSectionGroup, help="Manage local shortcuts for built-in commands.")
def alias_group() -> None:
    pass


@alias_group.command("set")
@click.argument("name")
@click.argument("expansion")
@click.option("--clobber", is_flag=True, help="Overwrite an existing alias.")
@click.option("-s", "--shell", is_flag=True, help="Shell evaluation is disabled.")
@click.pass_context
def set_alias(ctx: click.Context, name: str, expansion: str, clobber: bool, shell: bool) -> None:
    """Define an argv shortcut. Use $1, $2 for arguments or - to read from stdin."""
    if shell:
        raise click.UsageError(str(unsupported("ALIAS_SHELL")))
    if expansion == "-":
        expansion = sys.stdin.read().strip()
    _store(ctx, {name: expansion}, clobber)


@alias_group.command("list")
def list_aliases() -> None:
    """List aliases in an importable format."""
    for name, expansion in sorted(_load().items()):
        safe_echo(f"{name}: {json.dumps(expansion, ensure_ascii=False)}")


@alias_group.command("import")
@click.argument("filename", type=click.File("r", encoding="utf-8"), default="-")
@click.option("--clobber", is_flag=True, help="Overwrite existing aliases.")
@click.pass_context
def import_aliases(ctx: click.Context, filename, clobber: bool) -> None:
    """Import flat YAML (one name: expansion per line) from a file or stdin."""
    updates: dict[str, str] = {}
    for line in filename:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, _, value = line.strip().partition(":")
        value = value.strip()
        if not value or name in updates:
            raise click.UsageError("Expected unique name: expansion pairs.")
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except ValueError:
                raise click.UsageError("Invalid quoted expansion.") from None
        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1].replace("''", "'")
        updates[name] = value
    _store(ctx, updates, clobber)


@alias_group.command("delete")
@click.argument("name", required=False)
@click.option("--all", "delete_all", is_flag=True, help="Delete all aliases.")
def delete_alias(name: str | None, delete_all: bool) -> None:
    """Delete one alias or all aliases."""
    if (name is not None) == delete_all:
        raise click.UsageError("Specify either a name or --all.")
    aliases = _load()
    if name is not None and aliases.pop(name, None) is None:
        raise click.ClickException("Alias not found.")
    _save({} if delete_all else aliases)


alias_group.add_command(list_aliases, "ls")
