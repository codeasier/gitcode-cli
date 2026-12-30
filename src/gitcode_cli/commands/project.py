"""A limited gh project surface backed by organization Kanban boards."""

from __future__ import annotations

import json
from contextlib import redirect_stdout
from io import StringIO
from itertools import islice

import click

from ..context import AppContext
from ..formatters import output_result
from ..helptext import GCSectionGroup
from ..services.projects import MAX_ROWS, ProjectService, Row, parse_query
from ..utils import open_in_browser, safe_echo


@click.group("project", cls=GCSectionGroup, help="Work with GitCode organization Kanban boards by number (iid).")
def project_group() -> None:
    pass


def _options(f):
    f = click.option("--owner", required=True, multiple=True, help="One GitCode organization slug.")(f)
    f = click.option("--format", "fmt", type=click.Choice(["json"]), help="Use GitCode dashboard fields.")(f)
    f = click.option("-q", "--jq", help="Filter --format json output.")(f)
    f = click.option("-t", "--template", help="Apply a template to --format json output.")(f)
    return click.pass_context(f)


def _service(ctx: click.Context, owner: tuple[str, ...], *, write: bool = False) -> ProjectService:
    app: AppContext = ctx.obj["app"]
    if app.repo is not None or len(owner) != 1:
        raise click.UsageError("Use exactly one --owner without -R/--repo.")
    if write and not app.token:
        raise click.UsageError("Authenticate with gc before updating a dashboard.")
    if ctx.params.get("web") and (ctx.params.get("fmt") or ctx.params.get("closed")):
        raise click.UsageError("--web opens the unfiltered dashboard page; omit --format and --closed.")
    jq, template = ctx.params.get("jq"), ctx.params.get("template")
    if jq == "" or template == "" or ((jq or template) and (not ctx.params.get("fmt") or (jq and template))):
        raise click.UsageError("Use --format json with only one of --jq and --template.")
    return ProjectService(owner[0], app.token)


def _text(value: str) -> str:
    return value if value.isprintable() else json.dumps(value)


def _render(data: Row, fmt: str | None, jq: str | None, template: str | None) -> None:
    if jq or template:
        output_result(data, ",".join(data), jq, template, None)
    elif fmt:
        safe_echo(json.dumps(data, indent=2))
    elif "projects" in data:
        for row in data["projects"]:
            state = "closed" if row["status"] else "open"
            safe_echo(f"{row['iid']}\t{state}\t{_text(row['name'])}")
    elif "fields" in data:
        for row in data["fields"]:
            safe_echo(f"{_text(row['id'])}\t{_text(row['name'])}\t{_text(row['type'])}")
    elif "items" in data:
        for row in data["items"]:
            extra = "".join(f"\t{_text(v) if v is not None else '-'}" for v in row.get("fields", {}).values())
            safe_echo(
                f"{row['id']}\t{row['source_type']}\t{_text(row['repo'])}#{row['number']}\t{_text(row['title'])}{extra}"
            )
    else:
        safe_echo(f"{data['iid']}\t{_text(data['name'])}\n{_text(data['description'])}")


@project_group.command("list", help="List open organization boards.")
@click.option("--closed", is_flag=True, help="Include closed boards.")
@click.option("-L", "--limit", type=click.IntRange(1, MAX_ROWS), default=30, show_default=True)
@click.option("-w", "--web", is_flag=True, help="Open the organization's board list in the browser.")
@_options
def list_projects(ctx, owner, fmt, jq, template, limit, closed, web):
    service = _service(ctx, owner)
    if web:
        open_in_browser(f"https://gitcode.com/org/{service.owner}/kanban")
        return
    rows = service.boards(closed, min(100, limit))
    _render({"projects": list(islice(rows, limit))}, fmt, jq, template)


project_group.add_command(list_projects, "ls")


@project_group.command("view", help="View an organization board by number.")
@click.argument("number", type=click.IntRange(min=1))
@click.option("-w", "--web", is_flag=True, help="Open this board in the browser.")
@_options
def view_project(ctx, owner, fmt, jq, template, number, web):
    service = _service(ctx, owner)
    if web:
        open_in_browser(f"https://gitcode.com/org/{service.owner}/kanban/{number}")
        return
    _render(service.view(number), fmt, jq, template)


@project_group.command(
    "field-list", help="List fields observed on items. Empty columns are omitted; IDs are local name:NAME selectors."
)
@click.argument("number", type=click.IntRange(min=1))
@click.option("-L", "--limit", type=click.IntRange(1, MAX_ROWS), default=30, show_default=True)
@_options
def list_fields(ctx, owner, fmt, jq, template, number, limit):
    rows = _service(ctx, owner).fields(number)
    _render({"fields": rows[:limit], "totalCount": len(rows), "observedOnly": True}, fmt, jq, template)


@project_group.command("item-list", help="List board items by item ID, type, repository, number and title.")
@click.argument("number", type=click.IntRange(min=1))
@click.option("--field", multiple=True, help="Show an extra column by exact field name. Repeat for more columns.")
@click.option(
    "--field-id", multiple=True, help="Local name:NAME selector from field-list; GitCode exposes no field IDs."
)
@click.option(
    "--query",
    help="AND terms: title text, repo:ORG/REPO, is:issue|pr|open|closed|merged, "
    "assignee:LOGIN, label:NAME, status:VALUE (Status column). Prefix - to negate.",
)
@click.option("-L", "--limit", type=click.IntRange(1, MAX_ROWS), default=30, show_default=True)
@_options
def list_items(ctx, owner, fmt, jq, template, number, limit, field, field_id, query):
    if any(not selector.startswith("name:") for selector in field_id):
        raise click.UsageError("Use name:NAME from project field-list for --field-id.")
    field = (*field, *(selector.removeprefix("name:") for selector in field_id))
    if len(set(field)) != len(field) or any(not name.strip() for name in field):
        raise click.UsageError("Use distinct, nonempty names for --field.")
    service = _service(ctx, owner)
    filters = parse_query(query)
    rows = service.items(service.resolve(number), 100 if filters else min(100, limit), field, filters)
    _render({"items": list(islice(rows, limit))}, fmt, jq, template)


def _ack(fmt, owner, number, action, jq, template) -> str:
    # These writes return no resource. Resolve formatting errors before any mutation,
    # then emit the prepared acknowledgement only after a successful response.
    if not fmt:
        return f"{owner[0]} board #{number}: {action}\n"
    with redirect_stdout(StringIO()) as output:
        _render({"owner": owner[0], "iid": number, "action": action}, fmt, jq, template)
    return output.getvalue()


@project_group.command("close", help="Close a board or reopen it with --undo.")
@click.argument("number", type=click.IntRange(min=1))
@click.option("--undo", is_flag=True, help="Reopen a closed board.")
@_options
def close_project(ctx, owner, fmt, number, undo, jq, template):
    service = _service(ctx, owner, write=True)
    ack = _ack(fmt, owner, number, "reopened" if undo else "closed", jq, template)
    service.set_state(number, undo)
    click.echo(ack, nl=False)


@project_group.command("item-add", help="Add an issue or pull request from the same organization.")
@click.argument("number", type=click.IntRange(min=1))
@click.option("--url", multiple=True, required=True, help="GitCode issue or pull request URL.")
@_options
def add_item(ctx, owner, fmt, number, url, jq, template):
    if len(url) != 1:
        raise click.UsageError("Use exactly one --url.")
    service = _service(ctx, owner, write=True)
    ack = _ack(fmt, owner, number, "item added", jq, template)
    service.add(number, url[0])
    click.echo(ack, nl=False)


@project_group.command("item-delete", help="Remove a board association. The issue or pull request is preserved.")
@click.argument("number", type=click.IntRange(min=1))
@click.option("--id", "item_id", multiple=True, required=True, type=click.IntRange(min=1), help="ID from item-list.")
@_options
def remove_item(ctx, owner, fmt, number, item_id, jq, template):
    if len(item_id) != 1:
        raise click.UsageError("Use exactly one --id.")
    service = _service(ctx, owner, write=True)
    ack = _ack(fmt, owner, number, "item removed", jq, template)
    service.remove(number, item_id[0])
    click.echo(ack, nl=False)
