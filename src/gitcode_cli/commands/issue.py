from __future__ import annotations

import json
from pathlib import Path

import click

from ..adapters import IssueAdapter
from ..adapters.capabilities import capability_message, unsupported
from ..adapters.issue_actions import IssueUploads, apply_boards, prepare_boards, verify_issue
from ..adapters.issue_develop import create_issue_branch, linked_branches
from ..adapters.issues import issue_type_name, reaction_groups, validate_mention
from ..cli_compat import get_body_from_options
from ..errors import GCError
from ..formatters import format_issue_detail, format_issue_list, output_result
from ..helptext import GCSectionGroup, set_gc_help
from ..issue_related_prs import read_related_prs
from ..json_projection import project_issue
from ..repo import resolve_repo
from ..repo_read import resolve_origin_target
from ..services import IssueService, RepoService, UserService
from ..services.issue_comments import view_with_comments
from ..services.issue_status import status as repository_issue_status
from ..utils import (
    confirm,
    open_in_browser,
    prompt_if_missing,
    read_template_file,
    require_issue_number,
    resolve_issue_arg,
    safe_echo,
    safe_number,
)
from ._created_output import COMMON_FIELDS, created_output
from .issue_draft import preserve_issue
from .issue_pending import pending_options, register_pending_commands


def _echo_issue_summary(items: list[dict]) -> None:
    output = format_issue_list(items)
    if output:
        safe_echo(output)


def _issue_status_labels(item: dict) -> str:
    labels = item.get("labels") or []
    if isinstance(labels, str):
        return labels
    names = []
    for label in labels:
        if isinstance(label, dict):
            name = label.get("name") or label.get("title")
            if name:
                names.append(str(name))
        elif label:
            names.append(str(label))
    return ", ".join(names)


def _echo_issue_status(data: dict[str, list[dict]]) -> None:
    sections = [
        ("Issues assigned to you", data.get("assigned") or []),
        ("Issues opened by you", data.get("createdBy") or []),
    ]
    for title, items in sections:
        safe_echo(title)
        if not items:
            safe_echo("  No issues found")
            safe_echo("")
            continue
        for item in items:
            labels = _issue_status_labels(item)
            created_at = item.get("created_at") or item.get("createdAt") or ""
            safe_echo(
                f"  #{safe_number(item, '?')}  {str(item.get('state') or '').upper()}  "
                f"{item.get('title') or ''}  {labels}  {created_at}".rstrip()
            )
        safe_echo("")


def _format_issue_reference(item: dict | None, fallback: str) -> str:
    number = safe_number(item, fallback)
    title = item.get("title") if isinstance(item, dict) else None
    return f"#{number} ({title})" if title else f"#{number}"


def _normalize_issue_close_reason(reason: str | None) -> str | None:
    if reason == "not planned":
        return "not_planned"
    return reason


def _selected_issue_fields(json_fields: str | None) -> set[str]:
    return {field.strip() for field in json_fields.split(",")} if json_fields else set()


def _normalize_issue_item(item: dict, *, include_closed: bool) -> dict:
    data = project_issue(item)
    if include_closed:
        # Only the top-level GitCode lifecycle state determines closed.
        state = item.get("state")
        known = {"closed": True, "open": False, "opened": False}
        data["closed"] = known.get(state) if isinstance(state, str) else None
    if not data["state"] and item.get("issue_state") in ("opened", "closed"):
        data["state"] = "OPEN" if item["issue_state"] == "opened" else "CLOSED"
    if data["state"] == "CLOSED" and not data["closedAt"] and isinstance(item.get("finished_at"), str):
        data["closedAt"] = item["finished_at"] or None
    name = issue_type_name(item)
    data["issueType"] = {"name": name} if name else None
    detail = item.get("issue_type_detail")
    if name and isinstance(detail, dict) and detail.get("id") is not None:
        data["issueType"]["id"] = detail["id"]
    people = item.get("assignees")
    if people is None and "assignee" in item:
        people = [item["assignee"]] if item["assignee"] else []
    if isinstance(people, list):
        data["assignees"] = [project_issue({"user": actor})["author"] for actor in people]
    milestone = item.get("milestone")
    if isinstance(milestone, dict) and "due_on" in milestone:
        data["milestone"] = {**milestone, "dueOn": milestone["due_on"]}
    return data


def _check_repo(app, repo_name: str | None) -> None:
    if repo_name and app.repo and resolve_repo(repo_name) != resolve_repo(app.repo):
        raise click.UsageError("Conflicting global and issue repository targets.")


def _resolve_issue_target(app, repo_name: str | None, identifier: str) -> tuple[str, str, str, str | None]:
    _check_repo(app, repo_name)
    if identifier.startswith("#") and identifier[1:].isdigit():
        identifier = identifier[1:]
    url_owner, url_repo, number = resolve_issue_arg(identifier)
    if url_owner:
        assert url_repo is not None
        if (repo_name or app.repo) and resolve_repo(repo_name or app.repo) != (url_owner, url_repo):
            raise click.ClickException("Issue URL conflicts with --repo.")
        return url_owner, url_repo, number, identifier
    owner, repo = resolve_repo(repo_name or app.repo)
    return owner, repo, require_issue_number(identifier), None


def _validate_issue_comment_history_flags(
    *, create_if_none: bool, delete_last: bool, edit_last: bool, yes: bool, has_body_source: bool
) -> None:
    if create_if_none and not edit_last:
        raise click.UsageError(capability_message("ISSUE_CREATE_IF_NONE_REQUIRES_EDIT_LAST"))
    if create_if_none and delete_last:
        raise click.UsageError(capability_message("ISSUE_CREATE_IF_NONE_REQUIRES_EDIT_LAST"))
    if yes and not delete_last:
        raise click.UsageError("--yes can only be used together with --delete-last.")
    if edit_last and delete_last:
        raise click.UsageError("Specify only one of --edit-last or --delete-last.")
    if delete_last and has_body_source:
        raise click.UsageError("--delete-last cannot be used with --body, --body-file, or --editor.")


def _validate_issue_comment_body_sources(*, body: str | None, body_file: str | None, editor: bool, web: bool) -> None:
    selected = [body is not None, body_file is not None, editor, web]
    if sum(selected) > 1:
        raise click.UsageError("specify only one of --body, --body-file, --editor, or --web")


def _issue_comment_url(owner: str, repo: str, number: str, item: dict | None) -> str:
    if item:
        if item.get("html_url"):
            return str(item["html_url"])
        comment_id = item.get("id")
        if comment_id is not None:
            return f"https://gitcode.com/{owner}/{repo}/issues/{number}#issuecomment-{comment_id}"
    return f"https://gitcode.com/{owner}/{repo}/issues/{number}"


def _handle_issue_comment_history(
    *,
    adapter: IssueAdapter,
    owner: str,
    repo: str,
    number: str,
    body: str | None,
    edit_last: bool,
    delete_last: bool,
    create_if_none: bool,
    yes: bool,
    uploads: IssueUploads | None = None,
) -> None:
    if edit_last and body is None and not uploads:
        raise click.UsageError("--body or --body-file is required when not running interactively")
    if delete_last and not yes and not confirm("Delete your last issue comment?", default=False):
        raise click.ClickException("Aborted.")
    result = adapter.manage_comment_history(
        owner,
        repo,
        number,
        body=body,
        delete_last=delete_last,
        create_if_none=create_if_none,
        uploads=uploads,
    )
    if result.message == "deleted":
        safe_echo(f"Deleted last comment on issue #{number}")
        return
    if result.message == "created":
        safe_echo(_issue_comment_url(owner, repo, number, result.item))
        return
    safe_echo(_issue_comment_url(owner, repo, number, result.item))


@click.group("issue", cls=GCSectionGroup, help="Work with GitCode issues.")
def issue_group() -> None:
    pass


register_pending_commands(issue_group)


@issue_group.command("list")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("-s", "--state", type=click.Choice(["open", "closed", "all"]), default="open", show_default=True)
@click.option("-l", "--label", "labels", multiple=True, help="Require all named labels. Repeat or use commas.")
@click.option("-A", "--author", help="Filter by author login or @me.")
@click.option("-a", "--assignee", help="Filter by assignee login or @me.")
@click.option("-m", "--milestone", help="Filter by milestone title.")
@click.option("--type", "issue_type", help="Filter by GitCode issue type name (client-side).")
@click.option("--mention", help="Match literal @login in titles and descriptions only. Accepts @me.")
@click.option("--app", help="Filter by app author. Unsupported on GitCode.")
@click.option("-S", "--search", help="Keywords, no:assignee/label/milestone and sort:created-asc/updated-desc.")
@click.option("-L", "--limit", type=int, default=30, show_default=True, help="Maximum number of items to fetch.")
@click.option("-w", "--web", is_flag=True, help="Open the unfiltered issue list in the browser.")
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
def issue_list(
    ctx: click.Context,
    repo_name: str | None,
    state: str,
    labels: tuple[str, ...] | None,
    author: str | None,
    assignee: str | None,
    milestone: str | None,
    issue_type: str | None,
    mention: str | None,
    app: str | None,
    search: str | None,
    limit: int | None,
    web: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    if web and mention is not None:
        raise click.UsageError("The local --mention filter cannot be combined with --web.")
    validate_mention(mention)
    app_ctx = ctx.obj["app"]
    _check_repo(app_ctx, repo_name)
    if limit is not None and limit < 1:
        raise click.BadParameter("must be greater than 0", param_hint="--limit")
    if app is not None:
        raise unsupported("ISSUE_LIST_APP")
    if json_fields == "":
        safe_echo("Available fields: " + ", ".join(getattr(issue_list, "gc_json_fields", [])))
        raise click.exceptions.Exit(1)
    owner, repo = resolve_repo(repo_name or app_ctx.repo)
    if web:
        open_in_browser(f"https://gitcode.com/{owner}/{repo}/issues")
        return
    service = IssueService(app_ctx.client())
    adapter = IssueAdapter(service, UserService(service.client))
    items = adapter.list_issues(
        owner,
        repo,
        state=state,
        labels=labels,
        author=author,
        assignee=assignee,
        milestone=milestone,
        mention=mention,
        search=search,
        limit=limit,
        **({"issue_type": issue_type} if issue_type is not None else {}),
    )
    fields = _selected_issue_fields(json_fields)
    if "reactionGroups" in fields:
        for item in items:
            number = verify_issue(item, owner, repo)
            item["reactionGroups"] = reaction_groups(service, owner, repo, str(number))
    if json_fields or jq_query or template:
        items = [_normalize_issue_item(item, include_closed="closed" in fields) for item in items]
    output_result(
        items,
        json_fields,
        jq_query,
        template,
        default_formatter=_echo_issue_summary,
    )


@issue_group.command("view")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier")
@click.option("-w", "--web", is_flag=True, help="Open the issue in the web browser.")
@click.option("-c", "--comments", is_flag=True, help="View issue comments.")
@click.option("--json", "json_fields", is_flag=False, flag_value="", default=None, help="Output JSON fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def issue_view(
    ctx: click.Context,
    repo_name: str | None,
    identifier: str,
    web: bool,
    comments: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    if json_fields == "":
        safe_echo("Available fields: " + ", ".join(getattr(issue_view, "gc_json_fields", [])))
        raise click.exceptions.Exit(1)
    app = ctx.obj["app"]
    owner, repo, number, target_url = _resolve_issue_target(app, repo_name, identifier)
    if web:
        open_in_browser(target_url or f"https://gitcode.com/{owner}/{repo}/issues/{number}")
        return
    fields = _selected_issue_fields(json_fields)
    if "comments" in fields:
        if repo_name and app.repo and resolve_repo(repo_name) != resolve_repo(app.repo):
            raise click.UsageError("Conflicting global and issue view repository targets.")
        data = _normalize_issue_item(
            view_with_comments(owner, repo, number, app.token), include_closed="closed" in fields
        )
        if "reactionGroups" in fields:
            data["reactionGroups"] = reaction_groups(IssueService(app.client()), owner, repo, number)
        output_result(data, json_fields, jq_query, template, default_formatter=_echo_issue_summary)
        return
    service = IssueService(app.client())
    item = service.get(owner, repo, number)
    if "reactionGroups" in fields:
        verify_issue(item, owner, repo, number)
        assert isinstance(item, dict)
        item["reactionGroups"] = reaction_groups(service, owner, repo, number)
    output_item = (
        _normalize_issue_item(item, include_closed="closed" in fields)
        if item and (json_fields or jq_query or template)
        else item
    )
    if comments:
        comment_items = service.list_all_comments(owner, repo, number)
        data = dict(output_item) if output_item else {}
        data["comments"] = comment_items

        def default_formatter(data: dict) -> None:
            safe_echo(format_issue_detail(data))
            if comment_items:
                safe_echo("\nComments:")
                for comment in comment_items:
                    safe_echo(f"- {comment.get('body') or ''}")

        output_result(
            data,
            json_fields,
            jq_query,
            template,
            default_formatter=default_formatter,
        )
        return
    output_result(
        output_item,
        json_fields,
        jq_query,
        template,
        default_formatter=lambda data: safe_echo(format_issue_detail(data)),
    )


def _recover_issue(
    path: str, owner: str, repo: str
) -> tuple[str, str, tuple[str, ...], tuple[str, ...], str | None, str | None, str | None, tuple[str, ...]]:
    """Read a gh IssueMetadataState without interpreting any paths inside it."""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise click.ClickException("Unable to read issue recovery JSON.") from exc
    if not isinstance(state, dict) or state.get("Type") != 0 or state.get("Reviewers"):
        raise click.ClickException("Expected an issue recovery file without reviewers.")
    if state.get("Repository", f"{owner}/{repo}") != f"{owner}/{repo}":
        raise click.ClickException("Recovered draft belongs to a different repository.")
    issue_type, template = state.get("IssueType"), state.get("TemplatePath")
    if issue_type is not None and not isinstance(issue_type, str):
        raise click.ClickException("Invalid draft issue type.")
    if template is not None and (
        not isinstance(template, str) or not template.startswith((".gitcode/", ".github/", ".gitee/"))
    ):
        raise click.ClickException("Recovery cannot read local template files.")
    title, body = state.get("Title"), state.get("Body")
    if not isinstance(title, str) or not title.strip() or not isinstance(body, str):
        raise click.ClickException("Invalid issue title or body in recovery file.")

    def values(field: str) -> tuple[str, ...]:
        raw = state.get(field)
        if raw is None:
            return ()
        if not isinstance(raw, list) or not all(isinstance(v, str) and v.strip() for v in raw):
            raise click.ClickException(f"Invalid {field} in recovery file.")
        return tuple(raw)

    assignees, labels, milestones = values("Assignees"), values("Labels"), values("Milestones")
    if len(milestones) > 1:
        raise click.ClickException("Only one milestone can be restored.")
    projects = values("ProjectTitles")
    board_note = f" and update Kanban boards {projects!r}" if projects else ""
    if not confirm(f"Create recovered issue {title!r} in {owner}/{repo}{board_note}?", default=False):
        raise click.ClickException("Aborted.")
    return title, body, assignees, labels, milestones[0] if milestones else None, issue_type, template, projects


def _create_content(
    title: str | None, body: str | None, body_file: str | None, template: str | None, editor: bool
) -> tuple[str, str, str | None]:
    if editor and (body is not None or body_file is not None):
        raise click.UsageError("--editor cannot be combined with --body or --body-file.")
    if template and (body is not None or body_file is not None or editor):
        raise click.UsageError("--template cannot be used with --body, --body-file, or --editor.")
    if not editor:
        title = prompt_if_missing(title, "Title")
    template_path = None
    if template and template.startswith((".gitcode/", ".github/", ".gitee/")):
        if any(part in {"", ".", ".."} for part in template.split("/")) or "\\" in template:
            raise click.UsageError("Invalid repository template path.")
        template_path = template
        body = ""
    elif template:
        body = read_template_file(template)
    else:
        body = get_body_from_options(body=body, body_file=body_file, editor=editor)
    if body is None:
        if editor:
            raise click.ClickException("Editor was closed without saving an issue body.")
        raise click.UsageError("--title and --body are required when not running interactively")
    if editor and title is None:
        title, _, body = body.partition("\n")
        body = body.lstrip("\r\n")
    if not title or not title.strip():
        raise click.UsageError("Issue title cannot be empty.")
    if len(title) > 200:
        raise click.ClickException("title must be 200 characters or fewer")
    return title, body, template_path


@issue_group.command("create")
@pending_options("--blocked-by", "--blocking", "--parent")
@click.option("--attach", multiple=True, help="Upload files and append Markdown links. Repeat for more files.")
@click.option("-p", "--project", multiple=True, help="Add to an organization Kanban by exact title. Repeatable.")
@click.option("--recover", help="Restore a gh or gc issue JSON draft after confirmation.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("-t", "--title", help="Issue title (up to 200 characters).")
@click.option("-b", "--body", help="Issue description.")
@click.option("-a", "--assignee", multiple=True, help="Assign logins or @me. Repeat or separate with commas.")
@click.option("--type", "issue_type", help="Enterprise issue type name.")
@click.option("-e", "--editor", is_flag=True, help="Write in the editor. Without --title, the first line is the title.")
@click.option("-l", "--label", "labels", multiple=True, help="Add existing labels. Repeat or use commas.")
@click.option("-m", "--milestone", help="Set milestone by title or number.")
@click.option("-F", "--body-file", help="Read the description from a file or stdin (-).")
@click.option("-w", "--web", is_flag=True, help="Open the blank issue form in the browser.")
@click.option("--json", "json_fields", help="Output JSON. Optionally specify comma-separated fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option(
    "-T", "--template", help="Template file to use as the issue body, or a repository .gitcode/.github/.gitee path."
)
@click.pass_context
def issue_create(
    ctx: click.Context,
    repo_name: str | None,
    recover: str | None,
    attach: tuple[str, ...],
    project: tuple[str, ...],
    title: str | None,
    body: str | None,
    assignee: tuple[str, ...],
    issue_type: str | None,
    editor: bool,
    labels: tuple[str, ...] | None,
    milestone: str | None,
    body_file: str | None,
    web: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    app = ctx.obj["app"]
    _check_repo(app, repo_name)
    owner, repo = resolve_repo(repo_name or app.repo)
    if web and (project or attach):
        raise click.UsageError("--web cannot upload attachments or update Kanban boards.")
    if attach and (recover is not None or template is not None):
        raise click.UsageError("--attach cannot be combined with --recover or --template.")
    if attach and body is None and body_file is None and not editor:
        body = ""
    if recover is not None:
        if (
            editor
            or web
            or assignee
            or labels
            or project
            or any(value is not None for value in (title, body, body_file, template, milestone, issue_type))
        ):
            raise click.UsageError("--recover cannot be combined with other issue input sources.")
        title, body, assignee, labels, milestone, issue_type, template, project = _recover_issue(recover, owner, repo)
        if template:
            body = None
    if web:
        open_in_browser(f"https://gitcode.com/{owner}/{repo}/issues/new")
        return
    title, body, template_path = _create_content(title, body, body_file, template, editor)
    options = {}
    if issue_type is not None:
        options["issue_type"] = issue_type
    if template_path:
        options["template_path"] = template_path
    service = IssueService(app.client())
    adapter = IssueAdapter(service, UserService(service.client))
    uploads = IssueUploads(service, owner, repo, attach) if attach else None
    try:
        boards = prepare_boards(app.token, owner, repo, project)
        item = adapter.create_issue(
            owner,
            repo,
            title=title,
            body=body,
            assignee=",".join(assignee) or None,
            labels=labels,
            milestone=milestone,
            **({"uploads": uploads} if uploads else {}),
            **options,
        )
    except (GCError, click.ClickException):
        if recover is None:
            preserve_issue(
                {
                    "Type": 0,
                    "Repository": f"{owner}/{repo}",
                    "Title": title,
                    "Body": uploads.uploaded_body if uploads and uploads.uploaded_body is not None else body,
                    "Assignees": assignee,
                    "Labels": labels,
                    "Milestones": [milestone] if milestone else [],
                    "IssueType": issue_type,
                    "TemplatePath": template_path,
                    "ProjectTitles": project,
                },
                app.token,
            )
        raise
    if boards is not None:
        apply_boards(boards, item, owner, repo, written=True)
    item = created_output(
        item,
        kind="Issue",
        json_fields=json_fields,
        jq_query=jq_query,
        project=project_issue,
        read=lambda number: service.get(owner, repo, str(number)),
        requested_milestone=milestone is not None,
    )
    output_result(
        item,
        json_fields,
        jq_query,
        None,
        default_formatter=lambda data: safe_echo(data["html_url"]),
    )


@issue_group.command("close")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier")
@click.option("-c", "--comment", help="Leave a closing comment.")
@click.option("--duplicate-of", help="Close as a GitCode-limited duplicate approximation by posting a comment first.")
@click.option(
    "-r",
    "--reason",
    type=click.Choice(["completed", "not_planned", "not planned"]),
    help="Currently unsupported: no verified close-reason API contract.",
)
@click.pass_context
def issue_close(
    ctx: click.Context,
    repo_name: str | None,
    identifier: str,
    comment: str | None,
    duplicate_of: str | None,
    reason: str | None,
) -> None:
    if reason is not None:
        raise unsupported("ISSUE_CLOSE_REASON")
    app = ctx.obj["app"]
    owner, repo, number, _ = _resolve_issue_target(app, repo_name, identifier)
    approximated = duplicate_of is not None
    if duplicate_of is not None:
        duplicate_owner, duplicate_repo, duplicate_number = resolve_issue_arg(duplicate_of)
        if duplicate_number.lstrip("#") == number and (
            "/" not in duplicate_of or (duplicate_owner, duplicate_repo) == (owner, repo)
        ):
            raise click.UsageError("An issue cannot be a duplicate of itself.")
        duplicate_comment = f"This issue is considered a duplicate of {duplicate_of}."
        comment = f"{comment}\n\n{duplicate_comment}" if comment else duplicate_comment
    service = IssueService(app.client())
    adapter = IssueAdapter(service)
    result = adapter.close_issue(owner, repo, number, comment=comment, reason=_normalize_issue_close_reason(reason))
    approximation_note = (
        "Note: --duplicate-of is a GitCode-limited approximation; no native duplicate relationship was created."
    )
    issue_ref = _format_issue_reference(result.item, number)
    if result.message == "already_closed_commented":
        safe_echo(f"Issue {issue_ref} is already closed; posted comment")
        if approximated:
            safe_echo(approximation_note)
        return
    if result.message == "already_closed":
        safe_echo(f"Issue {issue_ref} is already closed")
        return
    safe_echo(f"Closed issue {issue_ref}")
    if approximated:
        safe_echo(approximation_note)


@issue_group.command("comment")
@click.option("--attach", multiple=True, help="Append uploaded file links. With --edit-last, preserve existing text.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier")
@click.option("-b", "--body", help="Comment text.")
@click.option("-F", "--body-file", help="Read the comment from a file or stdin (-).")
@click.option("--create-if-none", is_flag=True, help="With --edit-last, create a comment if you have none.")
@click.option("--delete-last", is_flag=True, help="Delete your latest comment.")
@click.option("--edit-last", is_flag=True, help="Replace your latest comment.")
@click.option("-e", "--editor", is_flag=True, help="Write the comment in your editor.")
@click.option("-w", "--web", is_flag=True, help="Open the issue in a browser to comment.")
@click.option("--yes", is_flag=True, help="Skip confirmation for --delete-last.")
@click.pass_context
def issue_comment(
    ctx: click.Context,
    repo_name: str | None,
    attach: tuple[str, ...],
    identifier: str,
    body: str | None,
    body_file: str | None,
    create_if_none: bool,
    delete_last: bool,
    edit_last: bool,
    editor: bool,
    web: bool,
    yes: bool,
) -> None:
    app = ctx.obj["app"]
    _validate_issue_comment_body_sources(body=body, body_file=body_file, editor=editor, web=web)
    if attach and (web or delete_last):
        raise click.UsageError("--attach cannot be combined with --web or --delete-last.")
    if web and (edit_last or delete_last or create_if_none or yes):
        raise click.UsageError("--web cannot manage comment history.")
    owner, repo, number, target_url = _resolve_issue_target(app, repo_name, identifier)
    if web:
        open_in_browser(target_url or f"https://gitcode.com/{owner}/{repo}/issues/{number}")
        return

    _validate_issue_comment_history_flags(
        create_if_none=create_if_none,
        delete_last=delete_last,
        edit_last=edit_last,
        yes=yes,
        has_body_source=body is not None or body_file is not None or editor,
    )
    history_mode = edit_last or delete_last
    body = get_body_from_options(body=body, body_file=body_file, editor=editor)
    if editor and body is None:
        raise click.ClickException("Editor was closed without saving a comment.")

    service = IssueService(app.client())
    adapter = IssueAdapter(service, UserService(service.client))
    uploads = IssueUploads(service, owner, repo, attach) if attach else None
    if uploads:
        verify_issue(service.get(owner, repo, number), owner, repo, number)

    if history_mode:
        _handle_issue_comment_history(
            adapter=adapter,
            owner=owner,
            repo=repo,
            number=number,
            body=body,
            edit_last=edit_last,
            delete_last=delete_last,
            create_if_none=create_if_none,
            yes=yes,
            uploads=uploads,
        )
        return

    body = uploads.append(body) if uploads else prompt_if_missing(body, "Comment")
    item = adapter.comment_issue(owner, repo, number, body=body)
    safe_echo(_issue_comment_url(owner, repo, number, item))


@issue_group.command("reopen")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier")
@click.option("-c", "--comment", help="Post a comment after reopening.")
@click.pass_context
def issue_reopen(ctx: click.Context, repo_name: str | None, identifier: str, comment: str | None) -> None:
    app = ctx.obj["app"]
    owner, repo, number, _ = _resolve_issue_target(app, repo_name, identifier)
    service = IssueService(app.client())
    adapter = IssueAdapter(service)
    result = adapter.reopen_issue(owner, repo, number, comment=comment)
    title = f" ({result.item.get('title')})" if isinstance(result.item, dict) and result.item.get("title") else ""
    if result.message == "already_open":
        safe_echo(f"! Issue #{safe_number(result.item, number)}{title} is already open")
        return
    safe_echo(f"✓ Reopened issue #{safe_number(result.item, number)}{title}")


@issue_group.command("edit")
@pending_options(
    "--add-blocked-by",
    "--add-blocking",
    "--add-sub-issue",
    "--parent",
    "--remove-blocked-by",
    "--remove-blocking",
    "!--remove-parent",
    "--remove-sub-issue",
    "!--remove-type",
)
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifiers", nargs=-1, required=True)
@click.option("--attach", multiple=True, help="Append file links to one issue, preserving its body unless replaced.")
@click.option("--add-project", multiple=True, help="Add to an organization Kanban by exact title. Repeatable.")
@click.option("--remove-project", multiple=True, help="Remove from an organization Kanban by exact title. Repeatable.")
@click.option("-t", "--title", help="Replace the title.")
@click.option("-b", "--body", help="Replace the description.")
@click.option("-F", "--body-file", help="Read the description from a file or stdin (-).")
@click.option("-a", "--add-assignee", multiple=True, help="Add logins or @me. Repeat or separate with commas.")
@click.option("-l", "--add-label", "add_labels", multiple=True, help="Add labels. Repeat or use commas.")
@click.option("-m", "--milestone", help="Set milestone by title or number.")
@click.option("--type", "issue_type", help="Enterprise issue type name.")
@click.option("--remove-assignee", multiple=True, help="Remove logins or @me. Repeat or separate with commas.")
@click.option("--remove-label", "remove_labels", multiple=True, help="Remove labels. Repeat or use commas.")
@click.option("--remove-milestone", is_flag=True, help="Remove the milestone from the issue.")
@click.pass_context
def issue_edit(
    ctx: click.Context,
    repo_name: str | None,
    identifiers: tuple[str, ...],
    attach: tuple[str, ...],
    add_project: tuple[str, ...],
    remove_project: tuple[str, ...],
    title: str | None,
    body: str | None,
    body_file: str | None,
    add_assignee: tuple[str, ...],
    add_labels: tuple[str, ...] | None,
    milestone: str | None,
    issue_type: str | None,
    remove_assignee: tuple[str, ...],
    remove_labels: tuple[str, ...] | None,
    remove_milestone: bool,
) -> None:
    app = ctx.obj["app"]
    targets = [_resolve_issue_target(app, repo_name, identifier)[:3] for identifier in identifiers]
    if len({(owner, repo) for owner, repo, _ in targets}) > 1:
        raise click.UsageError("All issues must belong to the same repository.")
    if attach and len(targets) != 1:
        raise click.UsageError("--attach can only edit a single issue.")
    if title is not None and (not title.strip() or len(title) > 200):
        raise click.UsageError("Provide a nonblank issue title of at most 200 characters.")
    body = get_body_from_options(body=body, body_file=body_file, editor=False)
    edit_fields = any(
        [
            attach,
            title is not None,
            body is not None,
            add_assignee,
            add_labels,
            milestone is not None,
            remove_assignee,
            issue_type is not None,
            remove_labels,
            remove_milestone,
        ]
    )
    if not (edit_fields or add_project or remove_project):
        raise click.UsageError("must specify at least one field to edit")
    service = IssueService(app.client())
    adapter = IssueAdapter(service, UserService(service.client))
    owner, repo, _ = targets[0]
    uploads = IssueUploads(service, owner, repo, attach) if attach else None
    boards = prepare_boards(app.token, owner, repo, add_project, remove_project)
    for owner, repo, number in dict.fromkeys(targets):
        item = (
            adapter.edit_issue(
                owner,
                repo,
                number,
                title=title,
                body=body,
                add_assignee=add_assignee or None,
                add_labels=add_labels,
                remove_assignee=remove_assignee or None,
                remove_labels=remove_labels,
                milestone=milestone,
                remove_milestone=remove_milestone,
                issue_type=issue_type,
                uploads=uploads,
            )
            if edit_fields
            else service.get(owner, repo, number)
        )
        if boards is not None:
            apply_boards(boards, item, owner, repo, number, written=edit_fields)
        safe_echo((item or {}).get("html_url") or f"Edited issue #{safe_number(item, number)}")


@issue_group.command("delete")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.argument("identifier")
@click.pass_context
def issue_delete(ctx: click.Context, repo_name: str | None, identifier: str, yes: bool) -> None:
    app = ctx.obj["app"]
    owner, repo, number, _ = _resolve_issue_target(app, repo_name, identifier)
    target = f"{owner}/{repo}#{number}"
    if not yes and not confirm(f"Delete issue {target}?", default=False):
        raise click.ClickException("Aborted.")
    service = IssueService(app.client())
    adapter = IssueAdapter(service)
    adapter.delete_issue(owner, repo, number)
    safe_echo(f"Deleted issue {target}")


_STATUS_FIELDS = (
    "author",
    "assignees",
    "body",
    "closed",
    "closedAt",
    "comments",
    "createdAt",
    "id",
    "issueType",
    "labels",
    "milestone",
    "number",
    "state",
    "title",
    "updatedAt",
    "url",
)
_STATUS_GROUPS = ("assigned", "createdBy", "mentioned")


def _status_projection(data: dict, fields: set[str], owner: str, repo: str) -> dict:
    result: dict = {"mentioned": None}
    for group in ("assigned", "createdBy"):
        result[group] = []
        for row in data[group]:
            item = _normalize_issue_item(row, include_closed="closed" in fields)
            item["url"] = f"https://gitcode.com/{owner}/{repo}/issues/{item['number']}"
            result[group].append({field: item.get(field) for field in fields})
    return result


@issue_group.command("status")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("--json", "json_fields", is_flag=False, flag_value="", default=None, help="Output JSON fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def issue_status(
    ctx: click.Context,
    repo_name: str | None,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    if json_fields == "":
        safe_echo("Available fields: " + ", ".join(_STATUS_FIELDS) + "; or assigned, createdBy, mentioned (null)")
        raise click.exceptions.Exit(1)
    app = ctx.obj["app"]
    target = repo_name if repo_name is not None else app.repo
    if target is None:
        target = resolve_origin_target()
    if not target:
        raise click.UsageError("Use -R OWNER/REPO to select a repository.")
    owner, repo = resolve_repo(target)
    if repo_name and app.repo and (owner, repo) != resolve_repo(app.repo):
        raise click.UsageError("Conflicting global and issue status repository targets.")
    fields = {key.strip() for key in json_fields.split(",")} if json_fields else set()
    if not fields.issubset(_STATUS_GROUPS) and not fields.issubset(_STATUS_FIELDS):
        raise click.UsageError("Select issue fields or status groups separately. See issue status --help.")
    data = repository_issue_status(owner, repo, app.token, fields=fields if fields.issubset(_STATUS_FIELDS) else None)
    if fields and fields.issubset(_STATUS_FIELDS):
        data = _status_projection(data, fields, owner, repo)
        json_fields = ",".join(_STATUS_GROUPS)
    if json_fields or jq_query or template:
        output_result(data, json_fields, jq_query, template, default_formatter=_echo_issue_status)
        return
    safe_echo(f"Relevant issues in {owner}/{repo}")
    safe_echo(capability_message("ISSUE_STATUS_GH_SEMANTICS"))
    _echo_issue_status(data)


set_gc_help(issue_status, gc_json_fields=list(_STATUS_FIELDS), gc_examples=["gc issue status --json number,title,url"])


@issue_group.command("develop")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier")
@click.option("-l", "--list", "list_only", is_flag=True, help="List only branches explicitly linked on GitCode.")
@click.option("-b", "--base", help="Create from this branch instead of the repository default.")
@click.option("-n", "--name", help="Create a branch with this name (default: issue-<number>).")
@click.option("--branch-repo", help="Create in a different GitCode OWNER/REPO.")
@click.option("-c", "--checkout", is_flag=True, help="Create and check out in a clean local clone.")
@click.option("--worktree", help="Create and check out in a new local worktree at this path.")
@click.pass_context
def issue_develop(
    ctx: click.Context,
    repo_name: str | None,
    identifier: str,
    base: str | None,
    name: str | None,
    list_only: bool,
    branch_repo: str | None,
    checkout: bool,
    worktree: str | None,
) -> None:
    create = checkout or any(value is not None for value in (base, name, branch_repo, worktree))
    if list_only and create:
        raise click.UsageError("--list cannot be combined with creation flags.")
    if checkout and worktree is not None:
        raise click.UsageError("Specify only one of --checkout or --worktree.")
    if branch_repo is not None and not branch_repo.strip():
        raise click.UsageError("--branch-repo requires OWNER/REPO.")
    app = ctx.obj["app"]
    owner, repo, number, _ = _resolve_issue_target(app, repo_name, identifier)
    service = IssueService(app.client())
    if list_only:
        branches = linked_branches(service.list_linked_branches(owner, repo, number))
        for branch in branches:
            safe_echo(branch)
        return
    target = resolve_repo(branch_repo) if branch_repo else (owner, repo)
    issue = service.get(owner, repo, number)
    if create:
        verify_issue(issue, owner, repo, number)
        same_repo = target == (owner, repo)
        if same_repo:
            safe_echo(
                "Linking replaces the complete branch list. Concurrent edits can race with this update.", err=True
            )
        branch = create_issue_branch(
            RepoService(service.client),
            *target,
            number,
            base=base,
            name=name,
            checkout=checkout,
            worktree=worktree,
            links=service if same_repo else None,
        )
        safe_echo(f"Created {target[0]}/{target[1]}:{branch}")
        if same_repo:
            safe_echo(f"Verified link to issue #{number}.")
        else:
            safe_echo("No native issue link was created. --list shows only explicitly linked branches.", err=True)
        return
    adapter = IssueAdapter(service)
    result = adapter.develop(owner, repo, number, base=base, name=name)
    if result.warning:
        safe_echo(result.warning)
    if result.message:
        safe_echo(result.message)
    open_in_browser(f"https://gitcode.com/{owner}/{repo}/issues/{number}")


@issue_group.command("related-prs", short_help="List GitCode-native PR associations observed for an issue")
@click.argument("number")
@click.option("-R", "--repo", "repo_name", help="Explicit GitCode OWNER/REPO (no origin inference).")
@click.pass_context
def issue_related_prs(ctx: click.Context, number: str, repo_name: str | None) -> None:
    """Print ordered JSON (id, number, repository) from one GitCode association read.

    Associations do not imply the PR closes this issue. The endpoint does not
    echo the issue or define a paginated or atomic snapshot. No mode or page is
    requested. Inconsistent identities and partial-response indicators fail closed.
    """
    app = ctx.obj["app"]
    if repo_name is not None and app.repo is not None and repo_name != app.repo:
        raise click.UsageError("Conflicting explicit GitCode repositories.")
    safe_echo(read_related_prs(repo_name if repo_name is not None else app.repo, number, app.token))


issue_group.add_command(issue_list, name="ls")
issue_group.add_command(issue_create, name="new")

set_gc_help(
    issue_group,
    gc_usage="gc issue <command> [flags]",
    gc_command_sections=[
        ("GENERAL COMMANDS", ["create", "list", "status"]),
        (
            "TARGETED COMMANDS",
            [
                "artifact",
                "close",
                "comment",
                "delete",
                "develop",
                "edit",
                "lock",
                "pin",
                "related-prs",
                "reopen",
                "transfer",
                "unlock",
                "unpin",
                "view",
            ],
        ),
    ],
    gc_examples=[
        "gc issue list",
        "gc issue create --label bug",
        "gc issue view 123 --web",
    ],
    gc_arguments_help=[
        "An issue can be supplied as argument in any of the following formats:",
        '- by number, e.g. "123"; or',
        '- by URL, e.g. "https://gitcode.com/OWNER/REPO/issues/123".',
    ],
)

issue_list.short_help = "List issues in a repository"
issue_list.help = (
    "List issues in a repository. By default, this only lists open issues. "
    "Select --json closed for a boolean, or null if the GitCode state is unknown. "
    "Comments are counts. Selecting reactionGroups reads reactions per issue. "
    "closedAt uses GitCode finished_at for closed issues when needed."
)
set_gc_help(
    issue_list,
    gc_usage="gc issue list [flags]",
    gc_aliases=["ls"],
    gc_json_fields=sorted((*_STATUS_FIELDS, "reactionGroups")),
    gc_examples=[
        'gc issue list --label "bug" --label "help wanted"',
        "gc issue list --author monalisa",
        "gc issue list --assignee @me",
        'gc issue list --milestone "The big 1.0"',
        'gc issue list --search "error no:milestone sort:created-asc"',
        "gc issue list --state all",
    ],
)

issue_view.short_help = "View an issue"
set_gc_help(issue_view, gc_json_fields=getattr(issue_list, "gc_json_fields", []))
issue_view.help = (
    "View an issue. Select --json comments for a bounded collection of verified issue comments. "
    "Select --json closed for a boolean, or null if the GitCode state is unknown. "
    "Select reactionGroups for per-emoji totals. "
    "closedAt uses GitCode finished_at for closed issues when needed."
)
issue_create.short_help = "Create a new issue"
issue_create.help = (
    "Create a new issue. Failed submissions save a private plaintext draft under ~/.config/gc/issue-drafts "
    "when possible. Check for an existing issue before recovery. Delete drafts when no longer needed."
)
set_gc_help(issue_create, gc_aliases=["new"], gc_json_fields=list(COMMON_FIELDS))
issue_close.short_help = "Close issue"
issue_close.help = "Close issue."
issue_comment.short_help = "Add a comment to an issue"
issue_comment.help = "Add a comment to an issue."
set_gc_help(
    issue_comment,
    gc_examples=[
        'gc issue comment 123 --body "I have a question"',
        "gc issue comment 123 --body-file comment.md",
        "gc issue comment 123 --edit-last --body-file comment.md",
        "gc issue comment 123 --web",
    ],
)
issue_reopen.short_help = "Reopen issue"
issue_reopen.help = "Reopen issue."
issue_edit.short_help = "Edit issues"
issue_edit.help = "Edit issues in one repository, sequentially. Earlier changes remain if a later edit fails."
set_gc_help(
    issue_edit,
    gc_usage="gc issue edit {<numbers> | <urls>} [flags]",
    gc_examples=['gc issue edit 12 13 --add-label bug,docs -m "Release 1"'],
)
issue_delete.short_help = "Delete issue"
issue_delete.help = "Permanently delete an issue using an unofficial GitCode endpoint."
set_gc_help(issue_delete, gc_usage="gc issue delete {<number> | <url>} [flags]")
issue_status.short_help = "Show status of relevant issues"
issue_status.help = (
    "Show open issues in one repository. Select issue fields across all groups, or select entire groups "
    "(assigned, createdBy, mentioned). Mentions are unavailable (null). Comments are counts."
)
issue_develop.short_help = "Manage linked branches for an issue"
issue_develop.help = (
    "Without flags, open the issue page. Any creation flag creates a remote branch. GitCode has "
    "no verified atomic create-and-link operation. Same-repository links are rechecked and verified, "
    "but concurrent updates can race. Cross-repository branches are not linked. --list shows native links only."
)
set_gc_help(issue_develop, gc_examples=["gc issue develop 42 -b main -n fix/42 -c", "gc issue develop 42 --list"])
