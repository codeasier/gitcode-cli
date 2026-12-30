"""Build GitCode web links from repository-relative input."""

from __future__ import annotations

import re
from urllib.parse import quote

import click

from ..context import AppContext
from ..helptext import GCSectionCommand
from ..repo import is_single_ref, resolve_repo
from ..services.repos import RepoService
from ..utils import open_in_browser, safe_echo

_SHA = re.compile(r"[0-9a-fA-F]{7,40}")


def _validate_ref(branch: str | None, commit: str | None) -> None:
    if branch is not None and commit is not None:
        raise click.UsageError("Specify only one of --branch and --commit.")
    if branch is not None and not is_single_ref(branch):
        raise click.BadParameter("Expected a branch name.", param_hint="--branch")
    if commit is not None and not _SHA.fullmatch(commit):
        raise click.BadParameter("Expected a 7–40 digit hexadecimal SHA.", param_hint="--commit")


def _content_url(app: AppContext, owner: str, name: str, target: str, branch: str | None, commit: str | None) -> str:
    directory = target.endswith("/")
    path = target.removeprefix("./").removesuffix("/")
    anchor = ""
    match = re.search(r":([0-9]+)$", path)
    if match:
        if directory or match[1].startswith("0"):
            raise click.UsageError("Specify a positive line number on a file.")
        path = path[: match.start()]
        anchor = "#L" + match[1]
    if not path.isprintable() or "\\" in path or any(part in ("", ".", "..") for part in path.split("/")):
        raise click.UsageError("Use a repository-relative path without empty, dot or parent segments.")
    ref = branch or commit
    if ref is None:
        repo = RepoService(app.client()).get(owner, name)
        ref = repo.get("default_branch") if isinstance(repo, dict) else None
        if not isinstance(ref, str) or not is_single_ref(ref):
            raise click.ClickException("Cannot determine the default branch. Specify --branch or --commit.")
    kind = "tree" if directory else "blob"
    return f"/{kind}/{quote(ref)}/{quote(path)}{anchor}"


@click.command(
    "browse", cls=GCSectionCommand, short_help="Open repositories, issues, pull requests, and more in the browser"
)
@click.argument("target", required=False, metavar="[NUMBER|PATH|COMMIT-SHA]")
@click.option("-R", "--repo", help="Select a [HOST/]OWNER/REPO.")
@click.option("-b", "--branch", help="Select a branch instead of the repository default.")
@click.option("-c", "--commit", help="Select a commit by SHA.")
@click.option("-a", "--actions", is_flag=True, help="Open GitCode Actions when enabled for this repository.")
@click.option("--blame", is_flag=True, help="Open the file, then select Blame (修改追溯) in GitCode.")
@click.option("-r", "--releases", is_flag=True, help="Open releases.")
@click.option("-s", "--settings", is_flag=True, help="Open repository settings.")
@click.option("-w", "--wiki", is_flag=True, help="Open the repository wiki.")
@click.option("-p", "--projects", is_flag=True, help="Open the owner's organization boards (organization repos only).")
@click.option("-n", "--no-browser", is_flag=True, help="Print the destination URL.")
@click.pass_context
def browse_cmd(ctx, target, repo, branch, commit, actions, blame, releases, settings, wiki, projects, no_browser):
    """Open a GitCode repository, issue (123), PR (!123), commit or path.

    Use a trailing slash for a directory or append :LINE to a file.
    Paths start at the repository root. Without a ref, paths require a
    repository metadata read to determine the default branch.
    """
    app: AppContext = ctx.obj["app"]
    if repo == "" or (repo is None and app.repo == "") or target == "":
        raise click.UsageError("Repository and target must be nonempty.")
    _validate_ref(branch, commit)
    if blame and (not target or target.endswith("/")):
        raise click.UsageError("--blame requires a file path.")
    destinations = ((actions, "actions"), (releases, "releases"), (settings, "setting"), (wiki, "wiki"))
    pages = [page for enabled, page in destinations if enabled]
    if (pages or projects) and (len(pages) + int(projects) > 1 or target or branch or commit):
        raise click.UsageError("Select one repository page without a target, branch or commit.")
    owner, name = resolve_repo(repo if repo is not None else app.repo)
    base = f"https://gitcode.com/{quote(owner, safe='')}/{quote(name, safe='')}"
    if projects:
        base = f"https://gitcode.com/org/{quote(owner, safe='')}"
        suffix = "/kanban"
    elif pages:
        suffix = "/" + pages[0]
    elif target is None:
        suffix = f"/tree/{quote(branch)}" if branch else f"/commit/{commit}" if commit else ""
    elif blame:
        suffix = _content_url(app, owner, name, target, branch, commit)
        safe_echo("On the GitCode file page, select Blame (修改追溯) beside the file name.", err=True)
    elif not branch and not commit and re.fullmatch(r"[!#]?[1-9][0-9]*", target):
        suffix = f"/pull/{target[1:]}" if target.startswith("!") else f"/issues/{target.removeprefix('#')}"
    elif not branch and not commit and _SHA.fullmatch(target):
        suffix = f"/commit/{target}"
    else:
        suffix = _content_url(app, owner, name, target, branch, commit)
    if no_browser:
        safe_echo(base + suffix)
    else:
        open_in_browser(base + suffix)
