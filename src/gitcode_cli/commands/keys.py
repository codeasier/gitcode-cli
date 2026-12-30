"""Account SSH keys. GitCode v5 exposes no separate signing-key API."""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import click

from ..context import AppContext
from ..errors import GCError
from ..helptext import GCSectionGroup
from ..services.keys import SSHKeyService
from ..utils import confirm, safe_echo


@click.group("ssh-key", cls=GCSectionGroup, short_help="Manage SSH keys")
@click.pass_context
def ssh_key_group(ctx: click.Context) -> None:
    """Manage SSH authentication keys on your GitCode account."""
    if isinstance(ctx.obj, dict):
        ctx.obj = ctx.obj["app"]


@ssh_key_group.command("list")
@click.pass_obj
def list_keys(ctx: AppContext) -> None:
    """List SSH keys by title, public key, ID and creation date."""
    service = SSHKeyService(ctx.client())
    seen: set[int] = set()
    for page in range(1, 101):
        rows = service.list_page(page, 100)
        if not isinstance(rows, list) or len(rows) > 100:
            raise GCError("Invalid SSH key list response")
        for row in rows:
            key_id = row.get("id") if isinstance(row, dict) else None
            if type(key_id) is not int or key_id <= 0 or key_id in seen:
                raise GCError("Invalid or repeated SSH key ID")
            seen.add(key_id)
            fields = (row.get("title"), row.get("key"), str(key_id), row.get("created_at", ""))
            if not all(isinstance(field, str) for field in fields):
                raise GCError("Invalid SSH key record")
            safe_echo("\t".join("".join(c for c in field if c.isprintable()) for field in fields))
        if len(rows) < 100:
            return
    raise GCError("SSH key pagination exceeded 100 pages")


ssh_key_group.add_command(list_keys, "ls")


def _read_public_key(filename: str | None) -> tuple[str, str]:
    if filename in (None, "-") and sys.stdin.isatty():
        raise click.UsageError("Provide a public key file or pipe a public key to stdin")
    try:
        with click.open_file(filename or "-", "rb") as source:
            data = source.read(65537)
        key = data.decode("utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise GCError("Cannot read SSH public key") from exc

    fields = key.split(maxsplit=2)
    if len(data) > 65536 or len(fields) < 2 or not key.isprintable() or "PRIVATE KEY" in key:
        raise GCError("Expected one OpenSSH public key")
    algorithm, encoded = fields[:2]
    if not algorithm.startswith(("ssh-", "ecdsa-", "sk-")):
        raise GCError("Expected an OpenSSH public key algorithm")
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise GCError("Invalid SSH public key encoding") from exc
    name = algorithm.encode()
    prefix = len(name).to_bytes(4, "big") + name
    if not blob.startswith(prefix) or len(blob) <= len(prefix):
        raise GCError("Invalid SSH public key format")
    return key, fields[2] if len(fields) == 3 else ""


@ssh_key_group.command("add")
@click.argument("key_file", required=False)
@click.option("-t", "--title", help="Key title (defaults to the comment, filename, or 'SSH key').")
@click.option("--type", "key_type", type=click.Choice(["authentication", "signing"]), default="authentication")
@click.pass_obj
def add_key(ctx: AppContext, key_file: str | None, title: str | None, key_type: str) -> None:
    """Add one OpenSSH public key from a file or stdin. Only authentication is supported."""
    if key_type != "authentication":
        raise click.UsageError("GitCode API v5 does not expose SSH signing keys")
    if title is not None and (not title.strip() or not title.isprintable()):
        raise click.UsageError("Provide a nonempty printable title")
    key, comment = _read_public_key(key_file)
    fallback = Path(key_file).name if key_file and key_file != "-" else "SSH key"
    SSHKeyService(ctx.client()).add(title or comment or fallback, key)
    safe_echo("Added SSH key", err=True)


@ssh_key_group.command("delete")
@click.argument("key_id", metavar="ID", type=click.IntRange(min=1))
@click.option("-y", "--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.pass_obj
def delete_key(ctx: AppContext, key_id: int, yes: bool) -> None:
    """Delete an SSH key by its numeric ID."""
    if not yes:
        if not sys.stdin.isatty():
            raise click.UsageError("Use --yes to delete an SSH key non-interactively")
        confirm(f"Delete SSH key {key_id} from your GitCode account?", abort=True)
    SSHKeyService(ctx.client()).delete(key_id)
    safe_echo(f"Deleted SSH key {key_id}", err=True)
