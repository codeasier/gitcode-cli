from __future__ import annotations

from typing import Any
from urllib.parse import quote

import click

from ..context import AppContext
from ..formatters import dump_json
from ..helptext import GCSectionGroup
from ..repo import is_single_ref, parse_repo_with_host, validate_gitcode_repo
from ..repo_read import resolve_origin_target
from ..services.repos import RepoService
from ..services.rulesets import RulesetService
from ..utils import get_current_git_branch, open_in_browser, require_prompt, safe_echo

_WEB_HELP = "Open the GitCode repository and show how to find branch protection."


@click.group("ruleset", cls=GCSectionGroup)
@click.option("-R", "--repo", help="Select [HOST/]OWNER/REPO.")
@click.pass_context
def ruleset_group(ctx: click.Context, repo: str | None) -> None:
    """Inspect GitCode repository branch protection only. Organization rules are unavailable."""
    if isinstance(ctx.obj, dict):
        ctx.obj = ctx.obj["app"]
    if repo is not None:
        ctx.obj = AppContext(token=ctx.obj.token, repo=repo)


def _target(app: AppContext, repo: str | None) -> tuple[str, str]:
    target = repo if repo is not None else app.repo
    return validate_gitcode_repo(*parse_repo_with_host(resolve_origin_target() if target is None else target))


def _open_protection(app: AppContext, repo: str | None, selection: str = "the desired branch") -> None:
    # GitCode documents the navigation path, but no stable rule-specific URL.
    owner, name = _target(app, repo)
    url = f"https://gitcode.com/{quote(owner, safe='')}/{quote(name, safe='')}"
    safe_echo(f"Opening {url}. Select Branches (分支), then click the protection icon beside {selection}.", err=True)
    open_in_browser(url)


def _rules(app: AppContext, repo: str | None) -> list[dict[str, Any]]:
    owner, name = _target(app, repo)
    data = RulesetService(app.client()).list_rules(owner, name)
    # The official schema shows an array; its success example shows a single rule.
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or any(
        not isinstance(rule, dict) or not isinstance(rule.get("name"), str) or not rule["name"].strip() for rule in data
    ):
        raise click.ClickException("Invalid GitCode branch protection response.")
    return data


@ruleset_group.command("list")
@click.option("-R", "--repo", help="Select [HOST/]OWNER/REPO.")
@click.option("-L", "--limit", type=click.IntRange(min=1), default=30, show_default=True, help="Maximum rules to list.")
@click.option("-w", "--web", is_flag=True, help=_WEB_HELP)
@click.pass_obj
def list_rules(app: AppContext, repo: str | None, limit: int, web: bool) -> None:
    """List repository branch protection patterns and their last update times."""
    if web:
        return _open_protection(app, repo)
    rules = _rules(app, repo)
    if not rules:
        safe_echo("No repository branch protection rules found.")
    for rule in rules[:limit]:
        safe_echo(f"{rule['name']}\t{rule.get('updated_at') or ''}".rstrip())


@ruleset_group.command("view")
@click.argument("pattern", required=False)
@click.option("-R", "--repo", help="Select [HOST/]OWNER/REPO.")
@click.option("-w", "--web", is_flag=True, help=_WEB_HELP)
@click.pass_obj
def view_rule(app: AppContext, pattern: str | None, repo: str | None, web: bool) -> None:
    """View a GitCode rule by exact branch pattern. Use the name from `gc ruleset list`."""
    if web:
        selection = f"a branch matching {pattern!r}" if pattern else "the desired branch"
        return _open_protection(app, repo, selection)
    rules = _rules(app, repo)
    if not rules:
        raise click.ClickException("No repository branch protection rules found.")
    if pattern is None:
        require_prompt("Specify a branch pattern.")
        pattern = click.prompt("Branch pattern", type=click.Choice([rule["name"] for rule in rules]))
    matches = [rule for rule in rules if rule["name"] == pattern]
    if len(matches) != 1:
        raise click.ClickException("Expected one matching branch pattern. See `gc ruleset list`.")
    safe_echo(dump_json(matches[0]))


@ruleset_group.command("check")
@click.argument("branch", required=False)
@click.option("-R", "--repo", help="Select [HOST/]OWNER/REPO.")
@click.option("--default", "use_default", is_flag=True, help="Check the repository's default branch.")
@click.option("-w", "--web", is_flag=True, help=_WEB_HELP)
@click.pass_obj
def check_rule(app: AppContext, branch: str | None, repo: str | None, use_default: bool, web: bool) -> None:
    """Show protection and push/merge flags reported by GitCode for an existing branch."""
    if use_default and branch is not None:
        raise click.UsageError("Specify either a branch or --default.")
    if web:
        if branch is not None and (branch == "HEAD" or not is_single_ref(branch)):
            raise click.ClickException("Specify a valid branch name or use --default.")
        selection = "the default branch" if use_default else repr(branch) if branch else "the current branch"
        return _open_protection(app, repo, selection)
    owner, name = _target(app, repo)
    service = RepoService(app.client())
    if use_default:
        metadata = service.get(owner, name)
        branch = metadata.get("default_branch") if isinstance(metadata, dict) else None
    elif branch is None:
        branch = get_current_git_branch()
    if not branch or branch == "HEAD" or not is_single_ref(branch):
        raise click.ClickException("Specify a valid branch name or use --default.")
    data = service.get_branch(owner, name, branch)
    if not isinstance(data, dict) or data.get("name") != branch or data.get("protected") not in (True, False):
        raise click.ClickException("Invalid GitCode branch protection status.")
    fields = ("name", "protected", "developers_can_push", "developers_can_merge", "can_push")
    safe_echo(dump_json({key: data[key] for key in fields if key in data}))
