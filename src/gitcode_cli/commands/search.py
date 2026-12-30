"""Search GitCode's documented global keyword indexes."""

from __future__ import annotations

import re
from itertools import zip_longest
from urllib.parse import urlencode

import click

from ..helptext import GCSectionGroup, set_gc_help
from ..json_projection import project_issue, project_pr, repo_is_archived
from ..repo import resolve_repo
from ..services.search import MAX_PAGES, MAX_PULL_RESULTS, PAGE_SIZES, SearchDetails, SearchService, search_pulls
from ..utils import open_in_browser, safe_echo
from ._listing_output import listing_options, render_listing, selected_fields
from ._search_details import detail_filter, mention_filter
from ._search_filters import local_filter, values
from ._search_repository import search_code, search_commits

# Deliberately smaller than GitHub's sets; the search response is not a full repository or issue.
_FIELDS = {
    "repositories": (
        "id",
        "name",
        "fullName",
        "description",
        "url",
        "createdAt",
        "updatedAt",
        "pushedAt",
        "defaultBranch",
        "forksCount",
        "isFork",
        "isPrivate",
        "stargazersCount",
        "openIssuesCount",
        "watchersCount",
        "hasIssues",
        "hasWiki",
        "homepage",
        "isArchived",
        "language",
        "license",
        "owner",
        "visibility",
    ),
    "issues": (
        "author",
        "closedAt",
        "isPullRequest",
        "id",
        "number",
        "title",
        "state",
        "body",
        "repository",
        "labels",
        "commentsCount",
        "url",
        "createdAt",
        "updatedAt",
    ),
    "users": ("id", "login", "name", "url", "createdAt", "avatarUrl"),
    "pulls": (
        "closedAt",
        "isDraft",
        "isPullRequest",
        "id",
        "number",
        "title",
        "state",
        "body",
        "author",
        "repository",
        "labels",
        "commentsCount",
        "url",
        "createdAt",
        "updatedAt",
        "headRefName",
        "baseRefName",
    ),
}
_COLUMNS = {
    "repositories": ("fullName", "description"),
    "issues": ("repository", "number", "state", "title"),
    "users": ("login", "name", "url"),
    "pulls": ("repository", "number", "state", "title"),
}


def _repo_flag(value: object) -> bool | None:
    # The GitCode schema documents integer flags; real examples use booleans.
    return bool(value) if type(value) in (bool, int) and value in (0, 1) else None


def _project(resource: str, item: dict) -> dict:
    if resource == "pulls":
        pr = project_pr({**item, "number": item.get("iid")})
        path = item.get("path_with_namespace")
        pr["repository"] = (
            {"nameWithOwner": path, "name": path.rsplit("/", 1)[-1]} if isinstance(path, str) and path else None
        )
        state = item.get("state")
        pr["state"] = state.upper() if state in ("open", "merged", "closed") else None
        pr["commentsCount"] = item.get("comment_num")
        pr["isPullRequest"] = True
        return {key: pr.get(key) for key in _FIELDS[resource]}
    if resource == "issues":
        issue = project_issue(item)
        repo = item.get("repository") or {}
        issue["repository"] = (
            {"name": repo.get("name"), "nameWithOwner": repo.get("full_name")} if isinstance(repo, dict) else None
        )
        issue["commentsCount"] = item.get("comments")
        issue["isPullRequest"] = False
        return {key: issue.get(key) for key in _FIELDS[resource]}
    aliases = {
        "fullName": "full_name",
        "url": "web_url" if resource == "repositories" else "html_url",
        "defaultBranch": "default_branch",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
        "pushedAt": "pushed_at",
        "stargazersCount": "stargazers_count",
        "forksCount": "forks_count",
        "openIssuesCount": "open_issues_count",
        "watchersCount": "watchers_count",
        "avatarUrl": "avatar_url",
    }
    result = {key: item.get(aliases.get(key, key)) for key in _FIELDS[resource]}
    if resource == "repositories":
        result["isFork"] = _repo_flag(item.get("fork"))
        result["hasIssues"] = _repo_flag(item.get("has_issue"))
        result["hasWiki"] = _repo_flag(item.get("has_wiki"))
        result["isArchived"] = repo_is_archived(item, from_list=True)
        result["owner"] = project_issue({"author": item.get("owner")})["author"]
        markers = [key for key in ("public", "internal", "private") if _repo_flag(item.get(key)) is True]
        result["visibility"] = markers[0] if len(markers) == 1 else None
        private = _repo_flag(item.get("private"))
        # Non-public is not synonymous with private (e.g. internal). Never infer
        # from public, or claim privacy if the same row explicitly marks both.
        result["isPrivate"] = None if private is True and _repo_flag(item.get("public")) is True else private
    return result


def _show_rows(resource: str, rows: list[dict], *, mixed: bool = False) -> None:
    for row in rows:
        display = dict(row)
        if resource in {"issues", "pulls"}:
            display["repository"] = (row["repository"] or {}).get("nameWithOwner")
            display["number"] = f"#{row['number']}" if row["number"] is not None else ""
            if mixed:
                display["number"] = ("PR " if row["isPullRequest"] else "Issue ") + display["number"]
        safe_echo("\t".join(str(display[col]) if display[col] is not None else "" for col in _COLUMNS[resource]))


def _native_filters(resource, target, filters):
    """Extract native options; leave remaining filters for local evaluation."""
    if target is not None and resource not in {"issues", "pulls"}:
        raise click.UsageError("The repository filter applies only to search issues or prs.")
    params = {}
    if resource in {"issues", "pulls"}:
        if target is not None and not filters["repo"]:
            filters["repo"] = (target,)
        if resource == "issues":
            params["state"] = filters.pop("state")
            if len(values(filters["repo"])) == 1:
                params["repo"] = "/".join(resolve_repo(filters.pop("repo")[0].split(",")[0].strip()))
    if resource == "repositories":
        if len(values(filters["owner"])) == 1:
            params["owner"] = filters.pop("owner")[0].split(",")[0].strip()
        params["fork"] = filters.pop("fork")
        params["language"] = filters.pop("language")
        if params["language"] is not None and not params["language"].strip():
            raise click.UsageError("--language cannot be empty.")
    return params


def _collect(app, resource, query, limit, order, sort, details, **filters):
    targets = filters.get("repo") or ((app.repo,) if app.repo is not None else ())
    extra = detail_filter(details, resource, filters, targets, listed=resource == "issues" and not query)
    mention = filters.pop("mentions", None)
    params = _native_filters(resource, app.repo, filters)
    local = local_filter(lambda item: _project(resource, item), resource, query, **filters)
    checks = [check for check in (local, mention_filter(mention) if mention is not None else None, extra) if check]
    matches = (lambda item: all(check(item) for check in checks)) if checks else None
    if not query and resource == "issues":
        if not params.get("repo"):
            raise click.UsageError("Without an issue keyword, specify exactly one --repo OWNER/REPO.")
        rows = details.issues(params["repo"], params["state"], sort, order, limit, matches)
    elif resource == "pulls":
        if not query and matches is None:
            raise click.UsageError("Provide a PR keyword or at least one filter.")
        rows = search_pulls(app.client(), query, limit, sort=sort, order=order, matches=matches)
    else:
        rows = SearchService(app.client()).search(
            resource, query, limit, sort=sort, order=order, matches=matches, **params
        )
    projected = []
    for row in rows:
        result = _project(resource, row)
        if extra and resource in {"issues", "pulls"}:
            result.update({key: value for key, value in row["_detail"].items() if key in result and value is not None})
        projected.append(result)
    return projected


def _run(
    ctx,
    resource,
    keywords,
    limit,
    order,
    json_fields,
    jq_query,
    template,
    sort,
    web=False,
    include_prs=False,
    **filters,
):
    fields = selected_fields(json_fields, _FIELDS[resource], jq_query, template)
    query = " ".join(keywords).strip()
    if not query and (resource not in {"issues", "pulls"} or keywords):
        raise click.UsageError("A search keyword is required by GitCode.")
    if re.search(r"(?:^|\s)-?[a-zA-Z][\w-]*:(?!//)\S+", query):
        raise click.UsageError("Raw search qualifiers are not supported. Use the documented command flags.")
    app = ctx.obj["app"]
    if web:
        if not query or app.repo or fields or order or sort or include_prs or any(filters.values()) or limit != 30:
            raise click.UsageError("--web supports a plain keyword only; GitCode opens its general search page.")
        open_in_browser("https://gitcode.com/search?" + urlencode({"q": query}))
        return
    if include_prs and (order or sort or limit > MAX_PULL_RESULTS):
        raise click.UsageError("--include-prs requires best match, no --order and a limit up to 1000.")
    details = SearchDetails(app.token)
    rows = _collect(app, resource, query, limit, order, sort, details, **filters)
    if include_prs:
        prs = _collect(app, "pulls", query, limit, order, sort, details, **filters)
        rows = [row for pair in zip_longest(rows, prs) for row in pair if row is not None][:limit]
    render_listing(rows, fields, jq_query, template, lambda data: _show_rows(resource, data, mixed=include_prs))


def _options(resource):
    def decorate(f):
        if resource != "users":
            f = click.option("-w", "--web", is_flag=True, help="Open general GitCode keyword search; no filters.")(f)
            f = click.option("--owner", multiple=True, help="Owner paths (repeat or comma-separate).")(f)
            fields = "name,description" if resource == "repositories" else "title,body"
            f = click.option(
                "--match", multiple=True, help=f"Require the literal phrase in any selected field ({fields})."
            )(f)
            for flag in ("--created", "--updated"):
                f = click.option(flag, help="API calendar date: YYYY-MM-DD, comparison or inclusive A..B.")(f)
        if resource in {"issues", "pulls"}:
            f = click.option("--language", help="Repository primary language (requires --repo).")(f)
            f = click.option("--visibility", multiple=True, help="Repository visibility (requires --repo).")(f)
            f = click.option("--archived", is_flag=True, help="Archived repositories only (requires --repo).")(f)
            f = click.option("--assignee", help="Assignee login (requires --repo).")(f)
            f = click.option("--commenter", help="Comment author login, including PR replies (requires --repo).")(f)
            f = click.option("--involves", help="Author, assignee, commenter or literal @mention (requires --repo).")(f)
            f = click.option("--no-assignee", is_flag=True, help="Verified unassigned results (requires --repo).")(f)
            f = click.option("--milestone", help="Exact milestone title (requires --repo).")(f)
            f = click.option("--no-milestone", is_flag=True, help="Verified absent milestone (requires --repo).")(f)
            f = click.option("--closed", help="Close date or range; issues use finished_at (requires --repo).")(f)
            f = click.option("--mentions", help="Literal @LOGIN in title or body only; excludes comments.")(f)
            f = click.option("--repo", "-R", multiple=True, help="One or more [HOST/]OWNER/REPO paths.")(f)
            f = click.option("--state", type=click.Choice(["open", "closed"]), help="Closed includes merged PRs.")(f)
            f = click.option("--label", multiple=True, help="Require all labels (repeat or comma-separate).")(f)
            f = click.option("--no-label", is_flag=True, help="Only results without labels.")(f)
            f = click.option("--comments", help="Comment count, comparison or inclusive range.")(f)
        f = click.argument("keywords", nargs=-1, required=resource not in {"issues", "pulls"})(f)
        f = click.option("--order", type=click.Choice(["asc", "desc"]), help="Sort direction (default: desc).")(f)
        f = click.option(
            "--limit",
            "-L",
            default=30,
            show_default=True,
            type=click.IntRange(1, MAX_PULL_RESULTS if resource == "pulls" else PAGE_SIZES[resource] * MAX_PAGES),
            help="Maximum number of results.",
        )(f)
        return listing_options(f)

    return decorate


@click.group(
    "search",
    cls=GCSectionGroup,
    help="Search GitCode by keyword. Raw GitHub qualifiers and global commit and code search are not supported.",
)
def search_group():
    pass


search_group.add_command(search_code)
search_group.add_command(search_commits)


@search_group.command("repos")
@_options("repositories")
@click.option("--topic", multiple=True, help="Require all GitCode project labels; up to 30 detail lookups.")
@click.option("--number-topics", help="Project label count or range; up to 30 detail lookups.")
@click.option("--stars", help="Star count, comparison or inclusive range.")
@click.option("--forks", help="Fork count, comparison or inclusive range.")
@click.option("--archived", is_flag=True, help="Only repositories explicitly marked archived.")
@click.option("--license", multiple=True, help="Exact license names from GitCode.")
@click.option("--visibility", multiple=True, help="Explicit public, private or internal markers in indexed results.")
@click.option("--language", help="Restrict to repositories in a language.")
@click.option(
    "--include-forks",
    type=click.Choice(["false"]),
    help="Request non-forks and verify the returned rows. Including or selecting only forks is not supported.",
)
@click.option(
    "--sort",
    type=click.Choice(["best-match", "updated", "stars", "forks"]),
    help="Sort matching repositories. Watch counts are available with --json watchersCount, not as a sort key.",
)
@click.pass_context
def search_repos(ctx, language, include_forks, sort, **options):
    """Find repositories across GitCode.

    --size is unavailable: GitCode does not establish repository size units.
    """
    order_by = {"updated": "last_push_at", "stars": "stars_count", "forks": "forks_count"}.get(sort)
    _run(
        ctx,
        "repositories",
        language=language,
        fork=include_forks,
        sort=order_by,
        **options,
    )


@search_group.command("issues")
@_options("issues")
@click.option("--author", help="Issue creator login (requires --repo).")
@click.option("--include-prs", is_flag=True, help="Alternate issue and PR hits, issues first; best match only.")
@click.option("--search-type", type=click.Choice(["lexical"]), expose_value=False, help="GitCode keyword search only.")
@click.option("--sort", type=click.Choice(["best-match", "created", "updated"]), help="Sort matching issues.")
@click.pass_context
def search_issues(ctx, sort, **options):
    """Find issues across GitCode. Use --include-prs for separate, interleaved search results.

    With one --repo and no keyword, scan up to 5 pages of 50 repository
    issues in creation order by default.
    """
    order_by = {"created": "created_at", "updated": "last_push_at"}.get(sort)
    _run(ctx, "issues", sort=order_by, **options)


@search_group.command("users")
@_options("users")
@click.option("--sort", type=click.Choice(["best-match", "joined"]), help="Sort matching users.")
@click.pass_context
def search_users(ctx, sort, **options):
    """Find users across GitCode (GitCode-specific)."""
    _run(ctx, "users", sort="joined_at" if sort == "joined" else None, **options)


@search_group.command("prs")
@_options("pulls")
@click.option("--draft", is_flag=True, help="Only drafts (requires --repo).")
@click.option("--merged-at", help="Merge date or range (requires --repo).")
@click.option("--author", help="GitCode author login.")
@click.option("-B", "--base", help="Exact target branch.")
@click.option("-H", "--head", help="Exact source branch.")
@click.option("--merged", is_flag=True, help="Only merged pull requests.")
@click.option("--sort", type=click.Choice(["best-match", "created", "updated"]), help="Sort matching pull requests.")
@click.pass_context
def search_prs(ctx, sort, **options):
    """Find pull requests across GitCode. Supply a keyword or at least one filter.

    All filters run locally on global search results, including queries without keywords.
    """
    if options["merged"] and options["state"] == "open":
        raise click.UsageError("--merged conflicts with --state open.")
    order_by = {"created": "created_at", "updated": "updated_at"}.get(sort)
    _run(ctx, "pulls", sort=order_by, **options)


for _resource, _command in (
    ("repositories", search_repos),
    ("issues", search_issues),
    ("users", search_users),
    ("pulls", search_prs),
):
    if _resource != "users":
        requirement = "Keyword required. " if _resource == "repositories" else ""
        _command.help = (_command.help or "").rstrip() + (
            f"\n\n{requirement}Local filters run before --limit on up to 100 pages "
            "of indexed matches; narrow the query if that bound is reached. Raw qualifiers are unsupported."
        )
    if _resource in {"issues", "pulls"}:
        _command.help = (_command.help or "") + (
            "\n\nRepository details and comments share a 30-request cap. Participation checks read up to "
            "2 pages of 50 comments per hit, and fail if a negative match cannot be verified. Detail-only JSON fields "
            "(closedAt, issue author, PR isDraft) may be null without these filters."
        )
    set_gc_help(_command, gc_json_fields=_FIELDS[_resource])
