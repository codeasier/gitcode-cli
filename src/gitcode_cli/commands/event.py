"""Read-only approximation of gh event listen using GitCode PR snapshots."""

from __future__ import annotations

import json
import re
import time
from uuid import uuid4

import click

from ..errors import APIError
from ..formatters import output_result
from ..helptext import GCSectionGroup, set_gc_help
from ..repo import resolve_repo
from ..services.pulls import PullRequestService
from ..utils import safe_echo
from . import _event_subscriptions as local

_HEAD = local.HEAD
_STATE = local.STATE
_INTERVAL = 5.0


def _seconds(value: str | None) -> float | None:
    if value is None:
        return None
    match = re.fullmatch(r"([0-9]{1,12}(?:\.[0-9]+)?)(ms|s|m|h)?", value)
    if match:
        seconds = float(match[1]) * {None: 1, "ms": 0.001, "s": 1, "m": 60, "h": 3600}[match[2]]
        if seconds > 0:
            return seconds
    raise click.BadParameter("Use positive seconds or a duration such as 30s or 10m.", param_hint="--timeout")


def _snapshot(pr, number: int, events: list[str]) -> dict:
    if not isinstance(pr, dict) or type(pr.get("number")) is not int or pr["number"] != number:
        raise APIError("Cannot verify the requested pull request.")
    result = {}
    if _HEAD in events:
        head = pr.get("head")
        sha = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(sha, str) or not sha.strip():
            raise APIError("Missing GitCode PR head SHA.")
        result[_HEAD] = sha
    if _STATE in events:
        state, draft = pr.get("state"), pr.get("draft")
        if state not in ("open", "closed", "merged") or type(draft) is not bool:
            raise APIError("Invalid GitCode PR state or draft flag.")
        result[_STATE] = (state, draft)
    return result


@click.group("event", cls=GCSectionGroup, help="Watch GitCode PR snapshots. Hosted subscriptions are unavailable.")
def event_group():
    pass


def _check_repo(ctx, resource):
    owner, repo, number = local.target(resource)
    app = ctx.obj["app"]
    if app.repo is not None and (not app.repo or resolve_repo(app.repo) != (owner, repo)):
        raise click.UsageError("--resource conflicts with --repo.")
    return owner, repo, number


@event_group.group(
    "subscription",
    cls=GCSectionGroup,
    help="Manage local 24-hour polling presets. "
    "No background listener, hosted URLs or credentials are stored. Run event listen --subscription ID.",
)
def subscription_group():
    pass


_JSON = click.option("--json", "fields", help="Output comma-separated fields; hosted URLs are null.")
_JQ = click.option("-q", "--jq", help="Filter JSON output using jq.")
_TEMPLATE = click.option("-t", "--template", help="Format JSON output with a template.")


def _format_options(fields, jq, template):
    if fields is not None and any(key.strip() not in local.FIELDS for key in fields.split(",")):
        raise click.UsageError("Supported JSON fields: " + ", ".join(local.FIELDS))
    if jq and template:
        raise click.UsageError("Use only one of --jq or --template.")


def _display(rows):
    for row in rows if isinstance(rows, list) else [rows]:
        safe_echo(f"{row['id']}\t{row['resourceUrl']}\t{','.join(row['eventTypes'])}\t{row['expiresAt']}")


@subscription_group.command("create", help="Save or reuse a local polling preset; print its ID.")
@click.option("--resource", required=True, help="https://gitcode.com/OWNER/REPO/pull/NUMBER")
@click.option("--event", multiple=True, required=True, help=f"Repeat or comma-separate: {_HEAD}, {_STATE}.")
@_JSON
@_JQ
@_TEMPLATE
@click.pass_context
def create_subscription(ctx, resource, event, fields, jq, template):
    _format_options(fields, jq, template)
    _check_repo(ctx, resource)
    row = local.create(resource, list(event))
    output_result(row, fields, jq, template, lambda item: safe_echo(item["id"]))


@subscription_group.command("list", help="List active local polling presets, newest first.")
@click.option("-L", "--limit", type=click.IntRange(min=1), default=30, show_default=True)
@_JSON
@_JQ
@_TEMPLATE
def list_subscriptions(limit, fields, jq, template):
    _format_options(fields, jq, template)
    output_result(local.subscriptions(limit), fields, jq, template, _display)


subscription_group.add_command(list_subscriptions, "ls")


@subscription_group.command("view", help="View a local polling preset.")
@click.argument("identity", metavar="ID")
@_JSON
@_JQ
@_TEMPLATE
def view_subscription(identity, fields, jq, template):
    _format_options(fields, jq, template)
    output_result(local.lookup(identity), fields, jq, template, _display)


for command in (create_subscription, list_subscriptions, view_subscription):
    set_gc_help(command, gc_json_fields=list(local.FIELDS))


@subscription_group.command("delete", help="Delete a local preset. Running listeners are unaffected.")
@click.argument("identity", metavar="ID")
def delete_subscription(identity):
    local.lookup(identity, delete=True)


@event_group.command(
    "listen",
    help="Poll a GitCode PR every 5 seconds. Emit synthetic CloudEvents for observed changes after the first read. "
    "Intermediate changes may be missed. Timeout is checked between requests.",
)
@click.option("--resource", help="https://gitcode.com/OWNER/REPO/pull/NUMBER")
@click.option("--event", multiple=True, help=f"Repeat or comma-separate: {_HEAD}, {_STATE}.")
@click.option("--subscription", help="Local polling preset ID, instead of --resource and --event.")
@click.option("--count", type=click.IntRange(min=1), help="Stop after this many events (default 1).")
@click.option("--follow", is_flag=True, help="Continue until interrupted or timed out.")
@click.option("--timeout", help="Positive seconds or a duration (ms, s, m, h); timeout exits with 8.")
@click.option("-q", "--jq", help="Filter each event using jq.")
@click.option("-t", "--template", help="Format each event with a template.")
@click.pass_context
def listen(ctx, resource, event, subscription, count, follow, timeout, jq, template):
    if follow and count is not None:
        raise click.UsageError("Use only one of --count or --follow.")
    if jq and template:
        raise click.UsageError("Use only one of --jq or --template.")
    duration = _seconds(timeout)
    if subscription is not None:
        if resource is not None or event:
            raise click.UsageError("--subscription cannot be combined with --resource or --event.")
        preset = local.lookup(subscription)
        resource, events = preset["resourceUrl"], preset["eventTypes"]
    else:
        if not resource or not event:
            raise click.UsageError("Provide --subscription or both --resource and --event.")
        events = local.event_types(event)
    owner, repo, number = _check_repo(ctx, resource)
    app = ctx.obj["app"]
    service = PullRequestService(app.client())
    api_url = f"https://api.gitcode.com/api/v5/repos/{owner}/{repo}/pulls/{number}"
    deadline = time.monotonic() + duration if duration is not None else None

    def remaining() -> float:
        if deadline is None:
            return _INTERVAL
        left = deadline - time.monotonic()
        if left <= 0:
            ctx.exit(8)
        return min(left, _INTERVAL)

    previous = _snapshot(service.get(owner, repo, number), number, events)
    safe_echo("Polling GitCode every 5s; synthetic events may miss intermediate changes.", err=True)
    emitted = 0
    while True:
        time.sleep(remaining())
        remaining()
        current = _snapshot(service.get(owner, repo, number), number, events)
        remaining()
        for name in events:
            if previous[name] == current[name]:
                continue
            payload = {
                "specversion": "1.0",
                "id": str(uuid4()),
                "source": resource,
                "type": name,
                "data": {"api_url": api_url, "synthetic": True},
            }
            if jq or template:
                output_result(payload, ",".join(payload), jq, template, None)
            else:
                safe_echo(json.dumps(payload, separators=(",", ":")))
            emitted += 1
            if not follow and emitted >= (count or 1):
                return
        previous = current
