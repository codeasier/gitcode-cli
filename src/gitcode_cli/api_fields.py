"""Parse gh-style fields before the REST transport validates the full payload."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import click

from .rest_api import MAX_BYTES, validate_field


def _insert(data: dict[str, Any], key: str, value: Any, *, empty: bool) -> None:
    # Only named object levels and a final [] are unambiguous without indices.
    array = key.endswith("[]")
    path = key.removesuffix("[]")
    if not re.fullmatch(r"[^\[\]]+(?:\[[^\[\]]+\]){0,31}", path) or (empty and not array):
        raise click.UsageError("Use key=value, key[subkey]=value, key[]=value or key[].")
    names = path.replace("]", "").split("[")
    for name in names:
        validate_field(name)
    for name in names[:-1]:
        data = data.setdefault(name, {})
        if not isinstance(data, dict):
            raise click.UsageError("Conflicting field types.")
    leaf = names[-1]
    if array and not empty:
        items = data.get(leaf)
        if leaf not in data:
            data[leaf] = [value]
        elif not isinstance(items, list) or not items:
            raise click.UsageError("Conflicting field types.")
        else:
            items.append(value)
    elif leaf in data:
        raise click.UsageError("Duplicate or conflicting field.")
    else:
        data[leaf] = [] if empty else value


def read_input(source: str, remaining: int) -> bytes:
    """Keep paths, file contents and OS diagnostics out of error messages."""
    try:
        if source == "-":
            raw = sys.stdin.buffer.read(remaining + 1)
        else:
            path = Path(source)
            if not path.is_file():
                raise ValueError
            with path.open("rb") as stream:
                raw = stream.read(remaining + 1)
        if len(raw) > remaining:
            raise ValueError
        return raw
    except (OSError, ValueError):
        raise click.UsageError("Unable to read request input or input exceeds the size limit.") from None


def parse_fields(
    raw_fields: tuple[str, ...], fields: tuple[str, ...], replacements: dict[str, str], *, as_query: bool
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    remaining = MAX_BYTES
    stdin_used = False
    for typed, specs in ((False, raw_fields), (True, fields)):
        for entry in specs:
            key, sep, text = entry.partition("=")
            if as_query:
                validate_field(key)
            value: Any = text
            if typed and text.startswith("@"):
                if as_query or (text == "@-" and stdin_used):
                    raise click.UsageError("File fields require a JSON body and may read stdin only once.")
                stdin_used |= text == "@-"
                raw = read_input(text[1:], remaining)
                remaining -= len(raw)
                try:
                    value = raw.decode("utf-8")
                except UnicodeError:
                    raise click.UsageError("Field input must be UTF-8.") from None
            elif typed and re.fullmatch(r"true|false|null|-?(?:0|[1-9][0-9]*)", text):
                try:
                    value = json.loads(text)
                except ValueError:
                    raise click.UsageError("Invalid typed field value.") from None
            elif typed:
                value = re.sub(r"\{(?:owner|repo|branch)\}", lambda m: replacements[m[0]], text)
            _insert(values, key, value, empty=not sep)
    return values
