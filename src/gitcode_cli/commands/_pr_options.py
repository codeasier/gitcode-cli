"""PR-specific local input, terminal output and unsupported platform operations."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import click

from ..adapters.capabilities import unsupported
from ..utils import edit_text


def reject_option(_ctx, param, value):
    if value is not None and value is not False and value != ():
        if param.name == "no_maintainer_edit":
            raise unsupported("PR_MAINTAINER_EDIT")
        if param.name == "app":
            raise unsupported("PR_LIST_APP")


def recover_text(path: str) -> tuple[str, str]:
    """Only import text, never restore a destination or write options from a file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise click.ClickException("Unable to read --recover JSON file.") from None
    if not isinstance(data, dict):
        raise click.UsageError("--recover requires a JSON object with title and body strings.")
    title, body = data.get("title", data.get("Title")), data.get("body", data.get("Body", ""))
    if not isinstance(title, str) or not title.strip() or not isinstance(body, str):
        raise click.UsageError("--recover requires a nonempty title and a string body.")
    return title, body


def create_text(title, body, body_file, editor, template, fill_mode, recover, fill_info):
    if recover is not None:
        if editor or template or fill_mode:
            raise click.UsageError("--recover cannot be combined with --editor, --template or fill options.")
        suggested_title, suggested_body = recover_text(recover)
    elif fill_mode:
        suggested_title, suggested_body = fill_info(fill_mode)
    else:
        suggested_title = suggested_body = None
    if title is None:
        title = suggested_title
    if body is None and body_file is None:
        body = suggested_body
    if template and (body is not None or body_file is not None or editor):
        raise click.UsageError("--template cannot be used with --body, --body-file, --editor, or fill body content.")
    if editor and title is None:
        if body is not None or body_file is not None:
            raise click.UsageError("Use --title with an explicit body, or write both in --editor.")
        edited = edit_text()
        if not edited or not edited.splitlines()[0].strip():
            raise click.ClickException("No title supplied in editor; no PR was created.")
        title, _, body = edited.partition("\n")
        return title.strip(), body.strip(), False
    return title, body, editor


def status_fields(json_fields, jq_query, template, scope, conflict_status, pr_fields):
    if (jq_query is not None or template is not None) and not json_fields:
        raise click.UsageError("--jq and --template require --json.")
    if jq_query is not None and template is not None:
        raise click.UsageError("--jq and --template are mutually exclusive.")
    fields = [key.strip() for key in json_fields.split(",")] if json_fields is not None else []
    allowed = {"repository", "number", "title"} if scope is not None else set(pr_fields) | {"isDraft"}
    if conflict_status:
        allowed.add("conflictCheck")
    if any(key not in allowed for key in fields):
        raise click.UsageError("Choose --json fields from: " + ", ".join(sorted(allowed)))
    return fields


def echo_diff(text: str, color: str, allow_escape_sequences: bool) -> None:
    if not allow_escape_sequences:
        text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", lambda m: f"\\x{ord(m[0]):02x}", text)
    if color == "always" or (color == "auto" and sys.stdout.isatty()):
        colors = {"+": "green", "-": "red", "@": "cyan"}
        text = "\n".join(
            click.style(line, fg=colors[line[0]]) if line and line[0] in colors else line for line in text.split("\n")
        )
    click.echo(text, color=True)
