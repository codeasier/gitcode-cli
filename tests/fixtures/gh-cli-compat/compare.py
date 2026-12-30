"""Compare every native gh path and option to the public gc parser, including aliases."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import click

from gitcode_cli.cli import main
from gitcode_cli.commands.help import walk_commands


def differences() -> dict[str, list[str] | None]:
    baseline = json.loads(Path(__file__).with_name("gh_surface.json").read_text(encoding="utf-8"))
    tree = {path[3:]: ctx for path, ctx in walk_commands(click.Context(main))}
    result: dict[str, list[str] | None] = {}
    for path, expected in baseline["commands"].items():
        if path not in tree:
            result[path] = None
            continue
        help_text = tree[path].get_help()
        params = {
            option: param
            for param in tree[path].command.params
            if isinstance(param, click.Option) and not param.hidden
            for option in param.opts + param.secondary_opts
            if re.search(r"(?<![\w-])" + re.escape(option) + r"(?![\w-])", help_text)
        }
        missing = []
        for names, takes_value in expected.items():
            spellings = names.split(",")
            canonical = params.get(spellings[-1])
            if canonical is None or canonical.is_flag == takes_value:
                missing.append(names)
            else:
                missing.extend(alias for alias in spellings[:-1] if params.get(alias) is not canonical)
        if missing:
            result[path] = missing
    return result


def field_differences() -> dict[str, list[str]]:
    """Only compare commands present on both sides. An empty section exposes no fields."""
    baseline = json.loads(Path(__file__).with_name("gh_surface.json").read_text(encoding="utf-8"))
    result = {}
    for path, ctx in walk_commands(click.Context(main)):
        expected = baseline["json_fields"].get(path[3:])
        if expected:
            section = ctx.get_help().partition("\nJSON FIELDS\n")[2].split("\n\n")[0]
            missing = sorted(set(expected).difference(re.findall(r"\w+", section)))
            if missing:
                result[path[3:]] = missing
    return result


if __name__ == "__main__":
    print(json.dumps(field_differences() if "--fields" in sys.argv else differences(), indent=2))
