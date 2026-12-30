from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from urllib.parse import quote, unquote

import click

from .. import repo_git
from ..adapters import RepoAdapter
from ..adapters.capabilities import unsupported
from ..errors import RepoResolutionError
from ..formatters import format_repo_detail, format_repo_list, output_result
from ..helptext import GCSectionCommand, GCSectionGroup, set_gc_help
from ..repo import is_single_ref, parse_remote_url_with_host, parse_repo_with_host, validate_gitcode_repo
from ..repo_clone_upstream import named_clone
from ..repo_default import configured_target, set_default, unset_default, view_default
from ..repo_json import REPOSITORY_FIELDS, project_repository
from ..repo_read import bounded_json, origin_target, validate_path, validate_target
from ..repo_read_dir import DEFAULT_FIELDS as READ_DIR_DEFAULT_FIELDS
from ..repo_read_dir import JSON_FIELDS as READ_DIR_JSON_FIELDS
from ..repo_read_dir import MAX_PAGE, encode_page, fetch_page, fetch_verified_tree
from ..repo_read_file import JSON_FIELDS as READ_FILE_JSON_FIELDS
from ..repo_read_file import METADATA_FIELDS, encode_file, fetch_file, write_file, write_stdout
from ..repo_sync_status import read_sync_status
from ..repo_templates import gitignore_group, license_group
from ..services import RepoService, UserService
from ..utils import confirm, open_in_browser, prompt_if_missing, safe_echo

REPO_VIEW_JSON_FIELDS = [*REPOSITORY_FIELDS, "stargazerCount"]
REPO_LIST_JSON_FIELDS = REPOSITORY_FIELDS
_JSON_HELP = (
    "\n\nJSON uses the returned repository data only. Missing or conflicting evidence is null.\n"
    "Use --json to select fields before --jq or --template.\n"
    "viewerPermission maps GitCode admin/push/pull to ADMIN/WRITE/READ; viewerSubscription reflects watched.\n"
    "watchers.totalCount is the watcher count. openIssues counts open issues only."
)


def _topics(values: tuple[str, ...]) -> tuple[str, ...]:
    names = tuple(s.strip().lower() for value in values for s in value.split(","))
    if any(not name or not name.isprintable() for name in names):
        raise click.UsageError("Specify nonempty project labels.")
    return names


def _login(app) -> str:
    user = UserService(app.client()).current()
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not login:
        raise click.ClickException("Unable to identify the authenticated GitCode account.")
    return validate_gitcode_repo(None, login, "repo")[0]


def _is_gitcode_host(host: str) -> bool:
    normalized = host.strip().lower().rstrip(".")
    return normalized == "gitcode.com" or normalized.endswith(".gitcode.com")


def _parse_repository_arg(repository: str) -> tuple[str, str]:
    """Parse OWNER/REPO, HOST/OWNER/REPO, or a gitcode.com URL into (owner, repo)."""
    value = repository.strip()
    try:
        host, owner, name = parse_remote_url_with_host(value)
    except RepoResolutionError:
        try:
            host, owner, name = parse_repo_with_host(value)
        except RepoResolutionError as exc:
            raise click.ClickException(
                "Invalid repository format. Use OWNER/REPO, HOST/OWNER/REPO, or a gitcode.com URL."
            ) from exc
    if host and not _is_gitcode_host(host):
        raise click.ClickException(
            f"Repository host '{host}' is not supported; gc works with gitcode.com repositories."
        )
    for segment in (owner, name):
        decoded = unquote(segment)
        if (
            not decoded
            or decoded in {".", ".."}
            or any(char in decoded for char in "/\\?#")
            or any(char.isspace() or ord(char) < 32 for char in decoded)
        ):
            raise click.ClickException(
                "Invalid repository format. Owner and repository must be nonempty path segments."
            )
    return owner, name


def _origin_repository_arg() -> str:
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RepoResolutionError("Unable to infer repo from current directory. Use -R OWNER/REPO.") from exc
    return result.stdout.strip()


def _resolve_repo_target(app, repo_name: str | None, repository: str | None) -> tuple[str, str]:
    # Do not use resolve_repo here: it discards hosts before they can be checked.
    target = _explicit_read_target(repository, repo_name, app.repo)
    return _parse_repository_arg(target or _origin_repository_arg())


def _echo_repo_list(items: list[dict]) -> None:
    output = format_repo_list(items)
    if output:
        safe_echo(output)


def _require_valid_limit(limit: int | None) -> None:
    if limit is not None and limit < 1:
        raise click.BadParameter("must be greater than 0", param_hint="--limit")


def _explicit_read_target(*values: str | None) -> str | None:
    if any(value is not None and not value.strip() for value in values):
        raise click.UsageError("Explicit repository selectors must not be empty.")
    return next((value for value in values if value is not None), None)


def _check_repo_output(json_fields: str | None, jq: str | None, template: str | None, fields: list[str]) -> None:
    if json_fields == "":
        safe_echo("Available fields: " + ", ".join(fields))
        raise click.exceptions.Exit(1)
    if json_fields is not None:
        for field in json_fields.split(","):
            if field.strip().split(".", 1)[0] not in fields:
                raise click.UsageError(f"Unknown repository JSON field: {field.strip()!r}. See --help.")
    if jq is not None and template is not None:
        raise click.UsageError("Use only one of --jq or --template.")
    if jq == "" or template == "":
        raise click.UsageError("Use a nonempty --jq expression or --template.")


def _git_clone(url: str, *extra_args: str) -> None:
    exit_code = subprocess.call(["git", "clone", url, *extra_args])
    if exit_code != 0:
        raise SystemExit(exit_code)


def _replace_repo_in_url(url: str, repo: str, new_name: str) -> str:
    for suffix in (f"{repo}.git", repo):
        if url.endswith(suffix):
            replacement = f"{new_name}.git" if suffix.endswith(".git") else new_name
            return url[: -len(suffix)] + replacement
    return url


def _update_origin_remote(owner: str, repo: str, new_name: str) -> None:
    """Best-effort: point the local `origin` remote at the renamed repository."""
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return
    url = result.stdout.strip()
    try:
        origin_host, origin_owner, origin_repo = parse_remote_url_with_host(url)
    except RepoResolutionError:
        return
    if not _is_gitcode_host(origin_host) or (origin_owner, origin_repo) != (owner, repo):
        return
    new_url = _replace_repo_in_url(url, repo, new_name)
    try:
        subprocess.run(
            ["git", "remote", "set-url", "origin", new_url],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return
    safe_echo("Updated the 'origin' remote URL.")


def _repo_url(item: dict | None, owner: str, repo: str) -> str:
    if isinstance(item, dict):
        url = item.get("html_url") or item.get("web_url")
        if url:
            return str(url)
    return f"https://gitcode.com/{owner}/{repo}"


def _fork_full_name(item: dict | None, repo: str) -> str:
    if isinstance(item, dict):
        full_name = item.get("full_name")
        if full_name:
            return str(full_name)
        namespace = item.get("namespace") or item.get("owner")
        if isinstance(namespace, dict):
            path = namespace.get("path") or namespace.get("login") or namespace.get("name")
            name = item.get("path") or item.get("name") or repo
            if path:
                return f"{path}/{name}"
    return repo


@click.group("repo", cls=GCSectionGroup, help="Work with GitCode repositories.")
def repo_group() -> None:
    pass


@repo_group.command("set-default", short_help="Select the default for repo view, read-file and read-dir")
@click.argument("repository", metavar="[REMOTE|[HOST/]OWNER/REPO]", required=False)
@click.option("-v", "--view", is_flag=True, help="Print the configured repository read default.")
@click.option("-u", "--unset", is_flag=True, help="Remove the configured repository read default.")
@click.pass_context
def repo_set_default(ctx: click.Context, repository: str | None, view: bool, unset: bool) -> None:
    """Select a local GitCode fetch remote for repo view, read-file and read-dir only.

    No other commands, including writes, use this setting. No network or authentication required.
    """
    if ctx.obj["app"].repo is not None:
        raise click.UsageError("Use a positional remote or repository, not -R, to set the default.")
    if sum((repository is not None, view, unset)) != 1:
        raise click.UsageError("Specify one existing remote or repository, --view, or --unset.")
    if view:
        target = view_default()
        if target is None:
            safe_echo("No GitCode read default is set; repo view, read-file and read-dir use origin.", err=True)
        else:
            safe_echo("/".join(target))
    elif unset:
        unset_default()
    elif repository is not None:
        set_default(repository)


@repo_group.command("view")
@click.option("-b", "--branch", help="Select a branch for the README or web page.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("repository", required=False)
@click.option("-w", "--web", is_flag=True, help="Open the repository in the web browser.")
@click.option(
    "--json",
    "json_fields",
    is_flag=False,
    flag_value="",
    default=None,
    help="Output JSON. Optionally specify comma-separated fields.",
)
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def repo_view(
    ctx: click.Context,
    branch: str | None,
    repo_name: str | None,
    repository: str | None,
    web: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    app = ctx.obj["app"]
    _check_repo_output(json_fields, jq_query, template, REPO_VIEW_JSON_FIELDS)
    if branch is not None and not is_single_ref(branch):
        raise click.UsageError("Specify one literal branch.")
    explicit = _explicit_read_target(repository, repo_name, app.repo)
    if explicit is not None:
        owner, repo = _parse_repository_arg(explicit)
    else:
        owner, repo = configured_target() or _parse_repository_arg(_origin_repository_arg())
    if web:
        suffix = "/tree/" + quote(branch, safe="/") if branch else ""
        open_in_browser(f"https://gitcode.com/{owner}/{repo}{suffix}")
        return
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    item = adapter.view(owner, repo)
    if not isinstance(item, dict):
        raise click.ClickException("Invalid GitCode repository response.")
    output_item = project_repository(item) if json_fields or jq_query or template else item
    if json_fields and "stargazerCount" in map(str.strip, json_fields.split(",")):
        count = item.get("stargazers_count")
        output_item["stargazerCount"] = count if type(count) is int and count >= 0 else None

    def default_formatter(data: dict) -> None:
        safe_echo(format_repo_detail(data))
        readme = adapter.get_readme(owner, repo, item if isinstance(item, dict) else None, branch=branch)
        if readme:
            safe_echo("")
            safe_echo("README:")
            safe_echo(readme)

    output_result(
        output_item,
        json_fields,
        jq_query,
        template,
        default_formatter=default_formatter,
    )


def _read_target(ctx: click.Context, repo_name: str | None) -> tuple[str, str]:
    app = ctx.obj["app"]
    target = _explicit_read_target(repo_name, app.repo)
    if target is None:
        default = configured_target()
        if default is not None:
            return default
        target = origin_target(_origin_repository_arg())
    return validate_gitcode_repo(*parse_repo_with_host(target))


def _read_fields(options: tuple[str, ...], allowed: tuple[str, ...]) -> tuple[str, ...] | None:
    if not options:
        return None
    fields = tuple(field.strip() for field in options[0].split(","))
    if len(options) != 1 or len(set(fields)) != len(fields) or any(field not in allowed for field in fields):
        raise click.UsageError("Use --json once, with distinct fields from: " + ", ".join(allowed))
    return fields


def _read_format(fields: tuple[str, ...] | None, jq: str | None, template: str | None) -> None:
    if (jq is not None or template is not None) and (
        not fields or not (jq or template) or (jq is not None and template is not None)
    ):
        raise click.UsageError("Use one of --jq or --template with --json.")


def _emit_read(data: bytes, fields: tuple[str, ...] | None, jq: str | None, template: str | None) -> None:
    if fields and (jq or template):
        output_result(json.loads(data), ",".join(fields), jq, template, default_formatter=safe_echo)
    else:
        click.open_file("-", "wb").write(data)


@repo_group.command("read-dir", short_help="List a GitCode directory")
@click.argument("path", required=False)
@click.option(
    "-R", "--repo", "repo_name", help="Select [HOST/]OWNER/REPO instead of the configured default or Git origin."
)
@click.option("--ref", help="Branch, commit or tree SHA (default: default branch). Pin a SHA when paging.")
@click.option("-q", "--jq", help="Filter verified --json output with jq.")
@click.option("-t", "--template", help="Format verified --json output.")
@click.option("--all", "read_all", is_flag=True, help="Read a complete tree by its tree SHA; omit PATH and --page.")
@click.option("--page", type=click.IntRange(1, MAX_PAGE), default=1, show_default=True, help="Page number to read.")
@click.option("--per-page", type=click.IntRange(1, 100), default=20, show_default=True, help="Entries per page.")
@click.option(
    "--json",
    "json_options",
    is_flag=False,
    multiple=True,
    flag_value=",".join(READ_DIR_DEFAULT_FIELDS),
    metavar="[FIELDS]",
    help="Output one JSON array (default: name,path,gitSHA,gitType). Select other fields explicitly.",
)
@click.pass_context
def repo_read_dir(
    ctx: click.Context,
    path: str | None,
    repo_name: str | None,
    ref: str | None,
    jq: str | None,
    template: str | None,
    read_all: bool,
    page: int,
    per_page: int,
    json_options: tuple[str, ...],
) -> None:
    """Read immediate directory entries without cloning. Omit PATH for the root of the specified ref."""
    fields = _read_fields(json_options, READ_DIR_JSON_FIELDS)
    _read_format(fields, jq, template)
    if read_all and (
        ref is None or path is not None or ctx.get_parameter_source("page") is not click.core.ParameterSource.DEFAULT
    ):
        raise click.UsageError("--all takes a tree SHA via --ref. Omit PATH and --page.")
    owner, name = _read_target(ctx, repo_name)
    token = ctx.obj["app"].token
    if ref is None:
        validate_target(owner, name, None)
        if path is not None:
            validate_path(path)
        detail = bounded_json("Tree", f"/repos/{owner}/{name}", {}, token, (owner, name))
        ref = detail.get("default_branch") if isinstance(detail, dict) else None
        if not isinstance(ref, str) or not is_single_ref(ref):
            raise click.ClickException("Cannot identify the default branch; specify --ref.")
    if read_all:
        entries = fetch_verified_tree(owner, name, ref, per_page, token)
        _emit_read(encode_page(entries, fields, token), fields, jq, template)
        return
    entries = fetch_page(owner, name, path, ref, page, per_page, token)
    if not entries:
        message = "No entries on this page; the Tree API does not confirm the path is an existing directory."
        if page == 1 and path is not None:
            raise click.ClickException(message + " Inspect its parent at the same commit to check the path.")
        safe_echo(message, err=True)
    _emit_read(encode_page(entries, fields, token), fields, jq, template)
    if len(entries) == per_page and page == MAX_PAGE:
        safe_echo("Full page at the maximum page number; remaining entries are unknown.", err=True)
    elif len(entries) == per_page:
        safe_echo(f"Full page; try --page {page + 1} with the same --ref and --per-page (it may be empty).", err=True)


set_gc_help(repo_read_dir, gc_json_fields=READ_DIR_JSON_FIELDS)


@repo_group.command("read-file", short_help="Read a file from a GitCode repository")
@click.option("-q", "--jq", help="Filter verified --json output with jq.")
@click.option("-t", "--template", help="Format verified --json output.")
@click.option("--allow-escape-sequences", is_flag=True, help="Write raw bytes to stdout, including terminal controls.")
@click.argument("path")
@click.option(
    "-R", "--repo", "repo_name", help="Select [HOST/]OWNER/REPO instead of the configured default or Git origin."
)
@click.option("--ref", help="Read this branch, tag, or commit (default: the repository default branch).")
@click.option("-o", "--output", type=click.Path(), help="Write the exact bytes to a local file (POSIX).")
@click.option(
    "--clobber",
    is_flag=True,
    help="With --output, atomically replace a regular file. Do not concurrently change the destination or its path.",
)
@click.option(
    "--json",
    "json_options",
    is_flag=False,
    multiple=True,
    flag_value=",".join(METADATA_FIELDS),
    metavar="[FIELDS]",
    help="Print verified metadata as JSON. Select content explicitly for canonical Base64.",
)
@click.pass_context
def repo_read_file(
    ctx: click.Context,
    jq: str | None,
    template: str | None,
    allow_escape_sequences: bool,
    path: str,
    repo_name: str | None,
    ref: str | None,
    output: str | None,
    clobber: bool,
    json_options: tuple[str, ...],
) -> None:
    """Read one file (up to 1 MiB) without cloning. Default stdout accepts safe UTF-8 text only."""
    fields = _read_fields(json_options, READ_FILE_JSON_FIELDS)
    _read_format(fields, jq, template)
    if fields is not None and output is not None:
        raise click.UsageError("Specify only one of --json and --output.")
    # Path() normalizes a trailing slash or /. away. Do not turn an explicit
    # directory spelling into permission to replace a file of the same name.
    if clobber and (output is None or os.path.basename(output) in {"", ".", ".."}):
        raise click.UsageError("--clobber requires --output FILE (an explicit filename).")
    owner, name = _read_target(ctx, repo_name)
    token = ctx.obj["app"].token
    content = fetch_file(owner, name, path, ref, token)
    if fields is not None:
        _emit_read(encode_file(path, content, fields, token), fields, jq, template)
    elif output is None and allow_escape_sequences:
        click.open_file("-", "wb").write(content)
    elif output is None:
        write_stdout(content)
    else:
        write_file(Path(output), content, clobber=clobber)


set_gc_help(repo_read_file, gc_json_fields=READ_FILE_JSON_FIELDS)


@repo_group.command("list")
@click.option("--topic", multiple=True, help="Require all specified GitCode project labels (repeat or comma-separate).")
@click.argument("owner", required=False)
@click.option("-L", "--limit", type=int, default=30, show_default=True, help="Maximum number of repositories to list.")
@click.option(
    "--visibility",
    type=click.Choice(["public", "private", "internal"]),
    help="Filter by repository visibility (applied client-side).",
)
@click.option("-l", "--language", help="Filter by primary coding language (applied client-side).")
@click.option("--fork", "fork_only", is_flag=True, help="Show only forks.")
@click.option("--source", is_flag=True, help="Show only non-forks.")
@click.option("--archived", is_flag=True, help="Show only confirmed archived repositories.")
@click.option("--no-archived", is_flag=True, help="Show only confirmed unarchived repositories.")
@click.option(
    "--json",
    "json_fields",
    is_flag=False,
    flag_value="",
    default=None,
    help="Output JSON. Optionally specify comma-separated fields.",
)
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def repo_list(
    ctx: click.Context,
    topic: tuple[str, ...],
    owner: str | None,
    limit: int | None,
    visibility: str | None,
    language: str | None,
    fork_only: bool,
    source: bool,
    archived: bool,
    no_archived: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    _check_repo_output(json_fields, jq_query, template, REPO_LIST_JSON_FIELDS)
    _require_valid_limit(limit)
    if fork_only and source:
        raise click.UsageError("specify only one of --fork or --source")
    if archived and no_archived:
        raise click.UsageError("specify only one of --archived or --no-archived")
    if owner and "/" in owner:
        raise click.UsageError("owner must be a username or organization, not OWNER/REPO")
    service = RepoService(ctx.obj["app"].client())
    adapter = RepoAdapter(service)
    items = adapter.list_repos(
        owner,
        limit=limit,
        fork=fork_only,
        source=source,
        visibility=visibility,
        language=language,
        archived=archived if archived or no_archived else None,
        topics=_topics(topic),
    )
    output_items = [project_repository(item) for item in items] if json_fields or jq_query or template else items
    output_result(
        output_items,
        json_fields,
        jq_query,
        template,
        default_formatter=_echo_repo_list,
    )


def _resolve_created_owner(item: dict | None, target_owner: str | None) -> str | None:
    """Derive the owner of a freshly created repository from the API response."""
    owner = target_owner
    if not item or owner:
        return owner
    namespace = item.get("namespace") or item.get("owner")
    if isinstance(namespace, dict):
        owner = namespace.get("path") or namespace.get("login") or namespace.get("name")
    elif isinstance(namespace, str) and namespace:
        owner = namespace
    if not owner:
        full_name = item.get("full_name") or item.get("path_with_namespace")
        if isinstance(full_name, str) and "/" in full_name:
            owner = full_name.split("/", 1)[0]
    return owner


@repo_group.command("create", context_settings={"help_option_names": ["--help"]})
@click.argument("name", required=False)
@click.option(
    "-s",
    "--source",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Existing Git repository root; defaults NAME to its directory name.",
)
@click.option("-r", "--remote", help="Remote to add in --source (default: origin).")
@click.option("--push", is_flag=True, help="Push the current branch from --source; mirror all refs for bare sources.")
@click.option("-p", "--template", help="GitCode OWNER/REPO to use as the project template.")
@click.option(
    "--hash-algorithm",
    type=click.Choice(["sha1"]),
    expose_value=False,
    help="Only the GitCode SHA-1 default is supported.",
)
@click.option("-d", "--description", help="Description of the repository.")
@click.option("--public", "public_repo", is_flag=True, help="Make the new repository public.")
@click.option("--private", "private_repo", is_flag=True, help="Make the new repository private (the default).")
@click.option("--internal", is_flag=True, help="Unsupported: GitCode has no internal repositories.")
@click.option("--add-readme", is_flag=True, help="Add a README file to the new repository.")
@click.option("-h", "--homepage", help="Repository home page URL.")
@click.option("--disable-issues", is_flag=True, help="Disable issues in the new repository.")
@click.option("--disable-wiki", is_flag=True, help="Disable wiki in the new repository.")
@click.option("-g", "--gitignore", "gitignore_template", help="Specify a gitignore template for the repository.")
@click.option("-l", "--license", "license_template", help="Specify an Open Source License for the repository.")
@click.option("-c", "--clone", is_flag=True, help="Clone the new repository to the current directory.")
@click.pass_context
def repo_create(
    ctx: click.Context,
    source: Path | None,
    remote: str | None,
    push: bool,
    template: str | None,
    name: str | None,
    description: str | None,
    public_repo: bool,
    private_repo: bool,
    internal: bool,
    add_readme: bool,
    homepage: str | None,
    disable_issues: bool,
    disable_wiki: bool,
    gitignore_template: str | None,
    license_template: str | None,
    clone: bool,
) -> None:
    app = ctx.obj["app"]
    if internal:
        raise unsupported("REPO_CREATE_INTERNAL")
    if public_repo and private_repo:
        raise click.UsageError("specify only one of --public or --private")
    if source is None and (push or remote is not None):
        raise click.UsageError("--push and --remote require --source.")
    if source is not None and (clone or template is not None):
        raise click.UsageError("--source cannot be combined with --clone or --template.")
    if (source is not None or template is not None) and (add_readme or gitignore_template or license_template):
        raise click.UsageError("Do not initialize files with --source or --template.")
    if template is not None:
        template = "/".join(_parse_repository_arg(template))
    remote = "origin" if remote is None else remote
    bare = False
    if source is not None:
        source = source.resolve()
        bare = repo_git.prepare_source(source, remote, push)
        name = name or source.name.removesuffix(".git")
    name = prompt_if_missing(name, "Repository name")
    target_owner: str | None = None
    repo_name = name
    if "/" in name:
        target_owner, repo_name = _parse_repository_arg(name)
    validate_gitcode_repo(None, target_owner or "user", repo_name)
    expected_owner = target_owner or (_login(app) if source is not None else None)
    private: bool = not public_repo
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    item = adapter.create_repo(
        repo_name,
        target_owner,
        description=description,
        private=private,
        auto_init=add_readme,
        homepage=homepage,
        has_issues=False if disable_issues else None,
        has_wiki=False if disable_wiki else None,
        gitignore_template=gitignore_template,
        license_template=license_template,
        project_template=template,
    )
    if source is not None and expected_owner:
        if not target_owner and (
            not isinstance(item, dict)
            or item.get("full_name") != f"{expected_owner}/{repo_name}"
            or item.get("path", repo_name) != repo_name
            or type(item.get("private")) not in (bool, int)
            or item["private"] != private
            or item.get("public", not private) != (not private)
            or item.get("visibility", "private" if private else "public") != ("private" if private else "public")
        ):
            raise click.ClickException(
                "Creation did not confirm owner, name and visibility. No remote or push attempted."
            )
        safe_echo(_repo_url(None, expected_owner, repo_name))
        repo_git.attach_source(source, remote, repo_git.clone_url(expected_owner, repo_name), push, bare)
        return
    _created_output(item, target_owner, repo_name, clone)


def _created_output(item: dict | None, target_owner: str | None, repo_name: str, clone: bool) -> None:
    if target_owner:
        # The adapter confirmed this exact identity. Do not substitute an
        # unrelated web or transport URL from the response.
        url = _repo_url(None, target_owner, repo_name)
        safe_echo(url)
        if clone:
            _git_clone(url + ".git")
        return
    item_dict = item if isinstance(item, dict) else None
    owner = _resolve_created_owner(item_dict, target_owner)
    if owner:
        safe_echo(_repo_url(item_dict, owner, repo_name))
    elif item_dict and (item_dict.get("html_url") or item_dict.get("web_url")):
        safe_echo(str(item_dict.get("html_url") or item_dict.get("web_url")))
    else:
        safe_echo(f"Created repository {repo_name}")
    if clone:
        if not owner or "/" in owner:
            raise click.ClickException("Created repository owner unconfirmed; no clone attempted.")
        _git_clone(repo_git.clone_url(owner, repo_name))


class _RepoCloneCommand(GCSectionCommand):
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        # Click removes the first "--" before the callback. Check this new mode
        # here so gh's -u NAME cannot accidentally select Git's upload-pack.
        prefix = args[: args.index("--")] if "--" in args else args
        if "--no-upstream" in prefix and any(
            arg.startswith("-") and arg not in {"--no-upstream", "--help"} for arg in prefix
        ):
            raise click.UsageError(
                "With --no-upstream, put native git clone options after --. Do not combine upstream modes.",
                ctx,
            )
        named = [v for v in prefix if v == "--upstream-remote-name" or v.startswith("--upstream-remote-name=")]
        if named and (
            len(named) != 1
            or "--" in args
            or any(v.startswith("-") and v not in named and v != "--help" for v in prefix)
        ):
            raise click.UsageError("Named-upstream clone accepts one explicit name and no native Git flags.", ctx)
        return super().parse_args(ctx, args)


@repo_group.command("clone", cls=_RepoCloneCommand, context_settings={"ignore_unknown_options": True})
@click.option("--no-upstream", is_flag=True, help="Do not discover or add a fork parent (the default).")
@click.option("--upstream-remote-name", help="Register the verified fork parent locally without fetching (POSIX).")
@click.argument("repository")
@click.argument("directory", required=False)
@click.argument("gitflags", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
def repo_clone(
    ctx: click.Context,
    repository: str,
    directory: str | None,
    gitflags: tuple[str, ...],
    no_upstream: bool,
    upstream_remote_name: str | None,
) -> None:
    if upstream_remote_name is not None:
        if gitflags or ctx.obj["app"].repo is not None or os.environ.get("GC_GH_PROXY_ACTIVE") == "1":
            raise click.UsageError("Use direct gc with one explicit fork and no additional options.")
        named_clone(repository, directory, upstream_remote_name, ctx.obj["app"].token)
        return
    app = ctx.obj["app"]
    if "/" not in repository and ":" not in repository:
        validate_gitcode_repo(None, "user", repository)
        repository = f"{_login(app)}/{repository}"
    owner, repo = _parse_repository_arg(repository)
    # With ignore_unknown_options, click may stuff a passthrough flag into the
    # optional `directory` positional; prepending whatever landed there keeps
    # the original argument order for `git clone`.
    clone_args: list[str] = [directory] if directory else []
    # An additional "--" in the explicit mode belongs to Git. Keep the
    # historical passthrough behavior for invocations without the new flag.
    clone_args.extend(gitflags if no_upstream else (arg for arg in gitflags if arg != "--"))
    _git_clone(repo_git.clone_url(owner, repo), *clone_args)


@repo_group.command("fork")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("repository", required=False)
@click.argument("gitflags", nargs=-1, type=click.UNPROCESSED)
@click.option("--clone/--no-clone", default=False, help="Clone the fork.")
@click.option("--org", help="Create the fork in an organization.")
@click.option("--fork-name", help="Specify the name and path of the new fork.")
@click.option(
    "--remote/--no-remote", default=None, help="Add the fork as a local remote. A matching origin becomes upstream."
)
@click.option("--remote-name", help="Add the fork under this remote name (default: origin).")
@click.option("--default-branch-only", is_flag=True, help="Unsupported: GitCode forks copy every branch.")
@click.pass_context
def repo_fork(
    ctx: click.Context,
    repo_name: str | None,
    repository: str | None,
    gitflags: tuple[str, ...],
    clone: bool,
    org: str | None,
    fork_name: str | None,
    remote: bool | None,
    remote_name: str | None,
    default_branch_only: bool,
) -> None:
    if default_branch_only:
        raise unsupported("REPO_FORK_DEFAULT_BRANCH_ONLY")
    if remote is False and remote_name is not None:
        raise click.UsageError("--remote-name cannot be combined with --remote=false.")
    remote = bool(remote or remote_name is not None)
    if remote and clone:
        raise click.UsageError("Choose --remote or --clone.")
    if gitflags and not clone:
        raise click.UsageError("Git flags require --clone.")
    app = ctx.obj["app"]
    owner, repo = _resolve_repo_target(app, repo_name, repository)
    remote_name = "origin" if remote_name is None else remote_name
    rename = remote and repo_git.prepare_fork_remote(remote_name)
    if rename and _parse_repository_arg(_origin_repository_arg()) != (owner, repo):
        raise click.UsageError("Cannot rename an unrelated origin. Choose another --remote-name.")
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    result = adapter.fork_repo(owner, repo, org=org, name=fork_name)
    item = result.item if isinstance(result.item, dict) else None
    full_name = _fork_full_name(item, repo)
    safe_echo(f"✓ Created fork {full_name}")
    if clone or remote:
        if "/" not in full_name:
            raise click.ClickException("Cannot verify fork destination. Check GitCode before retrying.")
        fork_owner, fork_name_part = full_name.rsplit("/", 1)
        url = repo_git.clone_url(fork_owner, fork_name_part)
        if remote:
            repo_git.attach_fork(remote_name, url, rename)
        else:
            _git_clone(url, *gitflags)


@repo_group.command("edit", context_settings={"help_option_names": ["--help"]})
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("repository", required=False)
@click.option("-d", "--description", help="New description of the repository.")
@click.option("-h", "--homepage", help="New home page URL.")
@click.option("--accept-visibility-change-consequences", is_flag=True, help="Required with --visibility.")
@click.option("--add-topic", multiple=True, help="Add GitCode project labels (repeat or comma-separate).")
@click.option("--remove-topic", multiple=True, help="Remove GitCode project labels (repeat or comma-separate).")
@click.option("--allow-forking/--disallow-forking", default=None, help="Allow forks of this repository.")
@click.option("--enable-discussions/--disable-discussions", default=None, help="Toggle the discussion module.")
@click.option("--delete-branch-on-merge/--keep-branch-on-merge", default=None, help="Delete merged source branches.")
@click.option("--enable-squash-merge/--disable-squash-merge", default=None, help="Allow squash merges.")
@click.option("--default-branch", help="New default branch name.")
@click.option("--visibility", type=click.Choice(["public", "private"]), help="Change repository visibility.")
@click.option(
    "--enable-issues/--disable-issues",
    "enable_issues",
    default=None,
    help="Enable or disable issues.",
)
@click.option("--enable-wiki/--disable-wiki", "enable_wiki", default=None, help="Enable or disable wiki.")
@click.pass_context
def repo_edit(
    ctx: click.Context,
    accept_visibility_change_consequences: bool,
    add_topic: tuple[str, ...],
    remove_topic: tuple[str, ...],
    allow_forking: bool | None,
    enable_discussions: bool | None,
    delete_branch_on_merge: bool | None,
    enable_squash_merge: bool | None,
    repo_name: str | None,
    repository: str | None,
    description: str | None,
    homepage: str | None,
    default_branch: str | None,
    visibility: str | None,
    enable_issues: bool | None,
    enable_wiki: bool | None,
) -> None:
    if visibility and not accept_visibility_change_consequences:
        raise click.UsageError("--visibility requires --accept-visibility-change-consequences.")
    additions, removals = _topics(add_topic), _topics(remove_topic)
    if set(additions).intersection(removals):
        raise click.UsageError("Cannot both add and remove a topic.")
    app = ctx.obj["app"]
    owner, repo = _resolve_repo_target(app, repo_name, repository)
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    adapter.edit_repo(
        owner,
        repo,
        description=description,
        homepage=homepage,
        default_branch=default_branch,
        private=None if visibility is None else visibility == "private",
        has_issues=enable_issues,
        has_wiki=enable_wiki,
        has_discussion=enable_discussions,
        allow_forking=allow_forking,
        delete_branch=delete_branch_on_merge,
        squash=enable_squash_merge,
        add_topics=additions,
        remove_topics=removals,
    )
    safe_echo(f"Edited repository {owner}/{repo}")


@repo_group.command("rename")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("new_name", required=False)
@click.option("-y", "--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.pass_context
def repo_rename(ctx: click.Context, repo_name: str | None, new_name: str | None, yes: bool) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_repo_target(app, repo_name, None)
    new_name = prompt_if_missing(new_name, "New repository name")
    validate_gitcode_repo(None, owner, new_name)
    if not yes and not confirm(f"Rename {owner}/{repo} to {new_name}?", default=False):
        raise click.ClickException("Aborted.")
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    adapter.rename_repo(owner, repo, new_name)
    safe_echo(f"✓ Renamed repository {owner}/{new_name}")
    _update_origin_remote(owner, repo, new_name)


@repo_group.command("delete")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("repository", required=False)
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.pass_context
def repo_delete(ctx: click.Context, repo_name: str | None, repository: str | None, yes: bool) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_repo_target(app, repo_name, repository)
    target = f"{owner}/{repo}"
    if not yes and not confirm(f"Delete repository {target}?", default=False):
        raise click.ClickException("Aborted.")
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    adapter.delete_repo(owner, repo)
    safe_echo(f"Deleted repository {target}")


def _archive_command(archived: bool) -> None:
    action = "archive" if archived else "unarchive"

    @repo_group.command(action, short_help=f"{action.capitalize()} an organization repository")
    @click.argument("repository", required=False)
    @click.option("-y", "--yes", is_flag=True, help="Skip confirmation.")
    @click.pass_context
    def change_archive(ctx: click.Context, repository: str | None, yes: bool) -> None:
        """Change GitCode organization repository archive status and verify it. Defaults to origin."""
        app = ctx.obj["app"]
        owner, repo = _resolve_repo_target(app, None, repository)
        validate_gitcode_repo(None, owner, repo)
        if not yes and not confirm(f"{action.capitalize()} {owner}/{repo}?", default=False):
            raise click.ClickException("Aborted.")
        RepoAdapter(RepoService(app.client())).archive_repo(owner, repo, archived)
        safe_echo(f"{action.capitalize()}d repository {owner}/{repo}")


_archive_command(True)
_archive_command(False)


@repo_group.command("sync-status", short_help="Query GitCode fork synchronization status without syncing")
@click.argument("repository", metavar="OWNER/FORK")
@click.option("-b", "--branch", required=True, multiple=True, help="One explicit fork branch to query.")
@click.pass_context
def repo_sync_status(ctx: click.Context, repository: str, branch: tuple[str, ...]) -> None:
    """Read the provider's status as JSON. Use a positional OWNER/FORK without -R; no branch is updated.

    Output includes a boolean repo_sync_result and a repo_sync_message string or null.
    """
    app = ctx.obj["app"]
    if app.repo is not None or len(branch) != 1:
        raise click.UsageError("Specify one positional OWNER/FORK and one --branch; do not use -R.")
    safe_echo(read_sync_status(repository, branch[0], app.token))


@repo_group.command("sync")
@click.option("-s", "--source", help="Require this upstream parent; GitCode cannot sync from arbitrary repositories.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("repository", required=False)
@click.option("-b", "--branch", help="Sync only this branch (default: the upstream's default branch).")
@click.pass_context
def repo_sync(
    ctx: click.Context, repo_name: str | None, repository: str | None, branch: str | None, source: str | None
) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_repo_target(app, repo_name, repository)
    service = RepoService(app.client())
    adapter = RepoAdapter(service)
    adapter.sync_repo(owner, repo, branch=branch, source=_parse_repository_arg(source) if source is not None else None)
    safe_echo(f'✓ Synced the "{owner}/{repo}" repository from its upstream source')


repo_group.add_command(repo_create, "new")
repo_group.add_command(repo_list, "ls")
repo_group.add_command(gitignore_group)
repo_group.add_command(license_group)

set_gc_help(
    repo_group,
    gc_usage="gc repo <command> [flags]",
    gc_command_sections=[
        ("GENERAL COMMANDS", ["clone", "create", "fork", "gitignore", "license", "list", "set-default"]),
        (
            "TARGETED COMMANDS",
            [
                "archive",
                "delete",
                "edit",
                "read-dir",
                "read-file",
                "rename",
                "sync",
                "sync-status",
                "unarchive",
                "view",
            ],
        ),
    ],
    gc_examples=[
        "gc repo list",
        "gc repo view owner/repo --web",
        "gc repo clone owner/repo",
    ],
    gc_arguments_help=[
        "A repository can be supplied as argument in any of the following formats:",
        '- by name, e.g. "OWNER/REPO" or "HOST/OWNER/REPO"; or',
        '- by URL, e.g. "https://gitcode.com/OWNER/REPO".',
        "When omitted, see the command help for its default repository behavior.",
    ],
)

repo_view.short_help = "View a repository"
repo_view.help = (
    "View a repository. With no explicit target, use the configured gc default if set, otherwise the git origin remote."
    " Use --json stargazerCount for the repository's star count (null when unavailable)." + _JSON_HELP
)
set_gc_help(
    repo_view,
    gc_usage="gc repo view [{<repository> | -R OWNER/REPO}] [flags]",
    gc_json_fields=REPO_VIEW_JSON_FIELDS,
    gc_examples=["gc repo view owner/repo --json defaultBranchRef --jq .defaultBranchRef.name"],
)
repo_list.short_help = "List repositories for a user or organization"
repo_list.help = (
    "Without OWNER, list repositories accessible to the authenticated user. With OWNER, list the user's public "
    "repositories or the organization's accessible repositories. Archive filters read list rows only. An invalid "
    "page or an unverified filter match fails without printing a partial list." + _JSON_HELP
)
set_gc_help(
    repo_list,
    gc_usage="gc repo list [<owner>] [flags]",
    gc_json_fields=REPO_LIST_JSON_FIELDS,
    gc_examples=[
        "gc repo list",
        "gc repo list owner",
        "gc repo list --limit 10 --visibility private",
        "gc repo list owner --archived --json nameWithOwner,isArchived",
        """gc repo list --json nameWithOwner,watchers --jq '.[] | [.nameWithOwner, .watchers.totalCount]'""",
    ],
)
repo_create.short_help = "Create a new repository"
repo_create.help = (
    "Create a new repository. Pass OWNER/NAME to create inside an organization."
    " New repositories are private unless --public is given."
)
set_gc_help(
    repo_create,
    gc_usage="gc repo create [{<name> | <owner>/<name>}] [flags]",
    gc_examples=[
        "gc repo create my-project --public --add-readme",
        'gc repo create my-org/my-project -d "Description"',
        "gc repo create --source . --private --push",
    ],
)
repo_clone.short_help = "Clone a repository locally"
repo_clone.help = (
    "Clone a GitCode repository. A bare name uses your authenticated account. Pass Git flags such as -u after --. "
    "Only direct gc with --upstream-remote-name and an explicit OWNER/FORK registers a verified parent."
)
set_gc_help(
    repo_clone,
    gc_usage=(
        "gc repo clone [--no-upstream] <repository> [<directory>] [-- <gitflags>...]\n"
        "       gc repo clone --upstream-remote-name NAME OWNER/FORK [DIRECTORY]"
    ),
    gc_examples=["gc repo clone --no-upstream owner/project work -- --depth 1"],
)
repo_fork.short_help = "Create a fork of a repository"
repo_fork.help = (
    "Create a fork. Defaults to the Git origin. Local changes require --clone or --remote; "
    "--remote-name implies --remote. Pass native clone flags after --."
)
set_gc_help(
    repo_fork,
    gc_usage="gc repo fork [{<repository> | -R OWNER/REPO}] [flags]",
)
repo_edit.short_help = "Edit repository settings"
repo_edit.help = (
    "Edit repository settings. Defaults to origin. Boolean options accept =false. "
    "Settings use separate requests; earlier changes may persist if a later request fails. "
    "Topic edits replace the project label list; avoid concurrent changes."
)
repo_rename.short_help = "Rename a repository"
repo_rename.help = "Rename a repository, updating the local origin remote URL when it points at the old name."
set_gc_help(
    repo_rename,
    gc_usage="gc repo rename [{<new-name> | -R OWNER/REPO <new-name>}] [flags]",
)
repo_delete.short_help = "Delete a repository"
repo_delete.help = "Delete a repository. With no argument, the repository is taken from the git origin remote."
set_gc_help(
    repo_delete,
    gc_usage="gc repo delete [{<repository> | -R OWNER/REPO}] [flags]",
)
repo_sync.short_help = "Sync a forked repository"
repo_sync.help = (
    "Sync a forked repository from its upstream source using the GitCode fork sync API."
    " Only one branch is synced. No local checkout is modified."
)
set_gc_help(
    repo_sync,
    gc_usage="gc repo sync [{<repository> | -R OWNER/REPO}] [flags]",
)
