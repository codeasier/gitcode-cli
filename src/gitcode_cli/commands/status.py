"""Cross-repository personal status."""

from __future__ import annotations

import click

from .._redact import redact
from ..helptext import GCSectionCommand
from ..repo import validate_gitcode_repo
from ..services.status import account_status
from ..utils import safe_echo


@click.command("status", cls=GCSectionCommand)
@click.option("-o", "--org", help="Show rows under this GitCode organization path.")
@click.option("-e", "--exclude", multiple=True, help="Exclude OWNER/REPO (repeat or comma-separate).")
@click.pass_context
def status_cmd(ctx: click.Context, org: str | None, exclude: tuple[str, ...]) -> None:
    """Show your GitCode work across repositories.

    Includes assigned open issues (first 100), assigned open PRs, PR review
    requests and unread mentions, issue and PR notifications (first 100 per
    type). Notifications may contain HTML. Reading leaves them unread.
    Filters apply locally to this snapshot. No checkout is required.
    """
    app = ctx.obj["app"]
    if app.repo is not None:
        raise click.UsageError("Account status does not accept -R; use --org or --exclude.")
    if org is not None:
        validate_gitcode_repo(None, org, "repo")
    excluded = set()
    for item in exclude:
        for raw in item.split(","):
            path = raw.strip()
            if path.count("/") != 1:
                raise click.UsageError("--exclude requires OWNER/REPO.")
            owner, name = path.split("/")
            validate_gitcode_repo(None, owner, name)
            excluded.add(path.casefold())
    groups = account_status(app.token)
    safe_echo("GitCode snapshot (first 100 assigned issues and 100 unread notifications per type)")
    for heading, rows in groups.items():
        safe_echo(f"\n{heading}")
        shown = 0
        for row in rows:
            path = (row.repository or "").casefold()
            if path in excluded or (org and not path.startswith(org.casefold() + "/")):
                continue
            line = redact(f"{row.repository or '(account)'} {row.text}", app.token)
            safe_echo("  " + "".join(char if char.isprintable() else " " for char in line))
            shown += 1
        if not shown:
            safe_echo("  None in this snapshot")
