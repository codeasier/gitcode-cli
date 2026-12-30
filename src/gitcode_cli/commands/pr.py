from __future__ import annotations

import json
import re
import sys

import click

from .._redact import redact
from ..adapters import PullRequestAdapter
from ..adapters.capabilities import unsupported
from ..audit import AUDIT_JSON_FIELDS, AuditThresholds, audit_error_result, audit_pull_request, is_fatal_audit_error
from ..cli_compat import (
    get_body_from_options,
    get_default_base_branch,
    get_fill_info,
    resolve_pr_identifier_or_current_branch,
)
from ..errors import APIError, GCError
from ..formatters import format_pr_audit_list, format_pr_detail, format_pr_list, output_result
from ..helptext import GCSectionGroup, set_gc_help
from ..personal_pr_status import SCOPES, personal_status
from ..pr_branch import change_branch, target_for
from ..pr_git import checkout_head, delete_head
from ..pr_update_plan import MAX_PR_NUMBER, build_update_plan
from ..pr_worktree import add_worktree, update_submodules
from ..repo import resolve_repo
from ..services import IssueService, PullRequestService, UserService
from ..utils import (
    confirm,
    edit_text,
    get_current_git_branch,
    open_in_browser,
    parse_pr_url,
    prompt_if_missing,
    read_body_file,
    read_template_file,
    require_prompt,
    resolve_pr_arg,
    safe_echo,
    safe_number,
)
from ._created_output import PR_FIELDS, created_output
from ._pr_diff_names import exclude_patterns, excluded
from ._pr_extras import PRExtras, attachment, check_create, checked_pr, checked_target
from ._pr_options import create_text, echo_diff, reject_option, status_fields
from ._pr_output import (
    VIEW_FIELDS,
    comment_url,
    creation_url,
    selected_collections,
    summary,
    view_collections,
    with_creation_url,
)


def _resolve_pr_repo(explicit: str | None, identifier: str | None) -> tuple[str, str]:
    target = parse_pr_url(identifier) if identifier else None
    if target:
        owner, repo, _ = target
        if explicit and resolve_repo(explicit) != (owner, repo):
            raise click.ClickException("Pull request URL conflicts with --repo.")
        return owner, repo
    return resolve_repo(explicit)


def _normalize_closing_issue(item: dict) -> dict:
    number = item.get("number")
    if isinstance(number, str) and number.isdigit():
        number = int(number)

    state = item.get("state")
    if isinstance(state, str):
        state = state.upper()
        if state == "OPENED":
            state = "OPEN"

    return {
        "number": number,
        "title": item.get("title"),
        "state": state,
        "url": item.get("html_url") or item.get("url"),
    }


def _json_field_requested(json_fields: str | None, field: str) -> bool:
    return json_fields is not None and field in {value.strip() for value in json_fields.split(",")}


def _split_merged_range(value: str) -> tuple[str | None, str | None]:
    if ".." in value:
        after, before = value.split("..", 1)
        return (after if after and after != "*" else None), (before if before and before != "*" else None)
    if value.startswith(">="):
        return value[2:], None
    if value.startswith(">"):
        return value[1:], None
    if value.startswith("<="):
        return None, value[2:]
    if value.startswith("<"):
        return None, value[1:]
    return value, value


def _extract_search_filters(
    search: str | None, state: str | None
) -> tuple[str | None, str | None, str | None, str | None]:
    if not search:
        return search, state, None, None
    remaining = search
    merged_after = None
    merged_before = None
    for match in re.finditer(r"(?:^|\s)merged:(\S+)", search):
        after, before = _split_merged_range(match.group(1))
        merged_after = after
        merged_before = before
        remaining = remaining.replace(match.group(0), " ", 1)
    for search_state in ("open", "closed", "merged"):
        if re.search(rf"(?:^|\s)is:{search_state}(?:\s|$)", search):
            state = search_state
            remaining = re.sub(rf"(?:^|\s)is:{search_state}(?=\s|$)", " ", remaining)
            break
    normalized_search = " ".join(remaining.split()) or None
    return normalized_search, state, merged_after, merged_before


def _advance_diff_line(
    raw_line: str, old_line: int, new_line: int, target_line: int, target_side: str
) -> tuple[bool, int, int]:
    prefix = raw_line[:1]
    if prefix == "-":
        return target_side == "LEFT" and old_line == target_line, old_line + 1, new_line
    if prefix == "+":
        return target_side == "RIGHT" and new_line == target_line, old_line, new_line + 1
    matched = (target_side == "LEFT" and old_line == target_line) or (
        target_side == "RIGHT" and new_line == target_line
    )
    return matched, old_line + 1, new_line + 1


def _validate_diff_line(diff_text: str, path: str, line: int, side: str) -> None:
    target_side = side.upper()
    if target_side not in {"LEFT", "RIGHT"}:
        raise click.UsageError("--side must be LEFT or RIGHT")

    old_line = None
    new_line = None
    in_target_file = False
    saw_target_file = False

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            old_line = None
            new_line = None
            in_target_file = False
            continue
        # TODO: Handle Git-quoted paths and deleted files whose +++ header is /dev/null.
        if raw_line.startswith("+++ b/"):
            in_target_file = raw_line[6:] == path
            saw_target_file = saw_target_file or in_target_file
            continue
        if not in_target_file:
            continue
        hunk = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw_line)
        if hunk:
            old_line = int(hunk.group(1))
            new_line = int(hunk.group(2))
            continue
        if old_line is None or new_line is None or raw_line.startswith("\\"):
            continue

        matched, old_line, new_line = _advance_diff_line(raw_line, old_line, new_line, line, target_side)
        if matched:
            return

    if not saw_target_file:
        raise click.ClickException(f"Path '{path}' was not found in the pull request diff.")
    raise click.ClickException(f"Line {line} on {target_side} side is not in the pull request diff.")


def _resolve_comment_position_from_line(
    service: PullRequestService, owner: str, repo: str, number: int, path: str | None, line: int | None, side: str
) -> int | None:
    if line is None:
        return None
    if path is None:
        raise click.UsageError("--path is required when using --line")
    diff_text = service.diff(owner, repo, number)
    _validate_diff_line(diff_text, path, line, side)
    # GitCode position is an absolute file line, not an ordinal within the diff.
    return line


@click.group("pr", cls=GCSectionGroup, help="Work with GitCode pull requests.")
def pr_group() -> None:
    pass


@pr_group.command("lock", short_help="Lock conversation on a pull request (unsupported)")
@click.argument("identifier", required=False)
@click.option("-R", "--repo")
@click.option("-r", "--reason", help="Lock reason: off_topic, resolved, spam or too_heated.")
def pr_lock(**_kwargs) -> None:
    """GitCode has no verified conversation lock operation."""
    raise unsupported("PR_DISCUSSION_LOCK")


@pr_group.command("unlock", short_help="Unlock conversation on a pull request (unsupported)")
@click.argument("identifier", required=False)
@click.option("-R", "--repo")
def pr_unlock(**_kwargs) -> None:
    """GitCode has no verified conversation unlock operation."""
    raise unsupported("PR_DISCUSSION_LOCK")


@pr_group.command("revert", short_help="Create a revert PR for a verified merge commit")
@click.argument("number", type=click.IntRange(min=1, max=MAX_PR_NUMBER))
@click.option("-R", "--repo", "repo_name", help="Explicit GitCode OWNER/REPO.")
@click.option("--merge-commit", required=True, help="Full SHA of the original two-parent merge.")
@click.option("-b", "--body", help="Body for the revert pull request.")
@click.option("-F", "--body-file", help="File containing the revert pull request body.")
@click.option("-d", "--draft", is_flag=True, help="Mark the revert pull request as a draft.")
@click.option("-t", "--title", help="Title for the revert pull request.")
@click.pass_context
def pr_revert(ctx, number, repo_name, merge_commit, title, body, body_file, draft) -> None:
    """Push a new branch and create a revert PR. Requires -R, SSH access, Git merge-tree
    with --merge-base, and an unchanged same-repository source branch. The merge must
    be among the latest 1000 first-parent commits of the recorded base. No branch is
    deleted if creating the PR fails."""
    app = ctx.obj["app"]
    target = target_for(repo_name, app.repo, number)
    body = get_body_from_options(body=body, body_file=body_file, editor=False)
    if title is not None and not title.strip():
        raise click.UsageError("Specify a nonempty revert title.")
    result = change_branch(
        target, app.token, PullRequestService(app.client()), merge=merge_commit, title=title, body=body, draft=draft
    )
    safe_echo(redact(result, app.token))


@pr_group.command("update-branch", short_help="Merge the verified base into a PR branch")
@click.argument("number", type=click.IntRange(min=1, max=MAX_PR_NUMBER))
@click.option("-R", "--repo", "repo_name", help="Explicit GitCode OWNER/REPO.")
@click.option("--rebase", is_flag=True, help="Unsupported: rewriting published history is disabled.")
@click.pass_context
def pr_update_branch(ctx, number, repo_name, rebase) -> None:
    """Fast-forward or merge in a disposable bare repository. Requires -R, SSH access,
    and current head/base SHAs on distinct branches of the same repository. Never
    updates the default branch. Use gc pr update-plan for a read-only comparison."""
    if rebase:
        raise unsupported("PR_UPDATE_REBASE")
    app = ctx.obj["app"]
    target = target_for(repo_name, app.repo, number)
    safe_echo(redact(change_branch(target, app.token, PullRequestService(app.client())), app.token))


@pr_group.command("merge")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-m", "--merge", is_flag=True, help="Merge the pull request.")
@click.option("-s", "--squash", is_flag=True, help="Squash the pull request.")
@click.option("-r", "--rebase", is_flag=True, help="Rebase the pull request.")
@click.option("-d", "--delete-branch", is_flag=True, help="Delete the remote branch after merge.")
@click.option("-b", "--body", help="Merge commit body.")
@click.option("-F", "--body-file", help="Read merge commit body from file or '-' for stdin.")
@click.option("-t", "--subject", help="Merge commit subject.")
@click.option("-A", "--author-email", help="Unsupported: GitCode controls the commit author email.")
@click.option("--auto", is_flag=True, help="Unsupported: GitCode has no verified auto-merge API.")
@click.option("--disable-auto", is_flag=True, help="Unsupported: no verified per-PR auto-merge API.")
@click.option("--match-head-commit", help="Unsupported: the GitCode merge API has no atomic expected-head condition.")
@click.option("--admin", is_flag=True, help="Request a force merge (requires GitCode administrator permission).")
@click.pass_context
def pr_merge(
    ctx: click.Context,
    repo_name: str | None,
    identifier: str | None,
    merge: bool,
    squash: bool,
    rebase: bool,
    delete_branch: bool,
    body: str | None,
    body_file: str | None,
    subject: str | None,
    author_email: str | None,
    auto: bool,
    disable_auto: bool,
    match_head_commit: str | None,
    admin: bool,
) -> None:
    if match_head_commit is not None:
        raise unsupported("PR_MERGE_MATCH_HEAD_COMMIT")
    if disable_auto:
        raise unsupported("PR_MERGE_DISABLE_AUTO")
    if author_email is not None:
        raise unsupported("PR_MERGE_AUTHOR_EMAIL")
    if auto:
        raise unsupported("PR_MERGE_AUTO")
    if sum([merge, squash, rebase]) > 1:
        raise click.UsageError("-m, -s, and -r are mutually exclusive. Specify only one merge method.")
    body = get_body_from_options(body=body, body_file=body_file, editor=False)
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    selected = [merge, squash, rebase]
    merge_method = ["merge", "squash", "rebase"][selected.index(True)] if any(selected) else "merge"
    pr_item = service.get(owner, repo, number)
    adapter = PullRequestAdapter(service)
    item = adapter.merge_pr(owner, repo, number, merge_method=merge_method, body=body, subject=subject, admin=admin)
    # The API schema uses an integer flag; its success example uses a boolean.
    merged = item.get("merged") if isinstance(item, dict) else None
    if merged is not True and not (type(merged) is int and merged == 1):
        raise click.ClickException(
            "Pull request merge was not confirmed. Verify its state before retrying; no branch deletion was attempted."
        )
    message = item.get("message")
    safe_echo(message if isinstance(message, str) and message else f"Merged pull request #{number}")
    if delete_branch:
        try:
            branch = delete_head(pr_item)
        except GCError as exc:
            raise click.ClickException(f"PR merged, but branch deletion was not confirmed: {exc}") from None
        safe_echo(f"Deleted remote branch {branch}")


@pr_group.command("comment")
@attachment
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-b", "--body")
@click.option("-F", "--body-file")
@click.option("--create-if-none", is_flag=True, help="Create a comment if none is found; requires --edit-last.")
@click.option("--delete-last", is_flag=True, help="Delete your most recent ordinary pull request comment.")
@click.option("--edit-last", is_flag=True, help="Edit your most recent ordinary pull request comment.")
@click.option("-e", "--editor", is_flag=True)
@click.option("-w", "--web", is_flag=True, help="Open the pull request in the web browser.")
@click.option(
    "--discussion-id",
    help="Reply to an existing discussion (gc extension). Find discussion_id with pr view --json comments.",
)
@click.option("--path")
@click.option("--position", type=int, help="Pass an absolute file line number directly to GitCode.")
@click.option("--line", type=int, help="Absolute file line number; validated against the pull request diff.")
@click.option(
    "--side",
    default="RIGHT",
    show_default=True,
    help="Side used only to validate --line: LEFT or RIGHT. GitCode receives no side; LEFT anchoring is best-effort.",
)
@click.option("--commit-id")
@click.option("--commit", "commit_id")
@click.option("--yes", is_flag=True, help="Skip confirmation when using --delete-last.")
@click.pass_context
def pr_comment(
    ctx: click.Context,
    attach: tuple[str, ...],
    repo_name: str | None,
    identifier: str | None,
    body: str | None,
    body_file: str | None,
    create_if_none: bool,
    delete_last: bool,
    edit_last: bool,
    editor: bool,
    web: bool,
    discussion_id: str | None,
    path: str | None,
    position: int | None,
    line: int | None,
    side: str,
    commit_id: str | None,
    yes: bool,
) -> None:
    history_mode = edit_last or delete_last
    if attach:
        _check_attachment_comment(
            ctx, repo_name, identifier, (web, history_mode), (discussion_id, path, position, line, commit_id)
        )
    if sum([body is not None, body_file is not None, editor, web]) > 1:
        raise click.UsageError("Specify only one of --body, --body-file, --editor, or --web.")
    _validate_pr_comment_history_flags(
        create_if_none=create_if_none,
        delete_last=delete_last,
        edit_last=edit_last,
        yes=yes,
        has_body_source=body is not None or body_file is not None or editor,
        conflicting_options=(
            discussion_id is not None
            or path is not None
            or position is not None
            or line is not None
            or ctx.get_parameter_source("side") != click.core.ParameterSource.DEFAULT
            or commit_id is not None
            or web
        ),
    )
    if discussion_id is not None:
        discussion_id = discussion_id.strip()
        if not discussion_id:
            raise click.UsageError("--discussion-id must not be empty")
        if discussion_id in {".", ".."} or any(char in discussion_id for char in "/\\?#%"):
            raise click.UsageError("--discussion-id must be a single path segment without URL-reserved characters")
        if (
            path is not None
            or position is not None
            or line is not None
            or ctx.get_parameter_source("side") != click.core.ParameterSource.DEFAULT
            or commit_id is not None
            or web
        ):
            raise click.UsageError(
                "--discussion-id cannot be used with --path, --position, --line, --side, --commit-id/--commit, or --web"
            )
    if commit_id:
        raise click.ClickException("GitCode PR comments do not support selecting a commit for line comments.")
    if line is not None and position is not None:
        raise click.UsageError("--line cannot be used with --position")
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    if web:
        pr_item = service.get(owner, repo, number)
        open_in_browser(pr_item["html_url"])
        return
    if history_mode:
        _handle_pr_comment_history(
            service, owner, repo, number, body, body_file, editor, delete_last, create_if_none, yes
        )
        return
    body = get_body_from_options(body=body, body_file=body_file, editor=editor)
    if attach:
        _post_attachment_comment(service, owner, repo, number, attach, app.token, editor, body)
        return
    body = prompt_if_missing(body, "Body")
    if discussion_id is not None:
        item = service.reply(owner, repo, number, discussion_id, body=body) or {}
        safe_echo(str(item.get("noteId") or "Reply posted."))
        return
    resolved_position = (
        position
        if position is not None
        else _resolve_comment_position_from_line(service, owner, repo, number, path, line, side)
    )
    item = service.comment(owner, repo, number, body=body, path=path, position=resolved_position)
    safe_echo(comment_url(owner, repo, number, item))


def _check_attachment_comment(ctx, repo_name, identifier, modes, inline):
    checked_target(ctx.obj["app"], repo_name, identifier or "")
    if (
        any(modes)
        or any(value is not None for value in inline)
        or ctx.get_parameter_source("side") != click.core.ParameterSource.DEFAULT
    ):
        raise click.UsageError("--attach requires a new ordinary PR comment without inline or web options.")


def _post_attachment_comment(service, owner, repo, number, attach, token, editor, body):
    if editor and body is None:
        raise click.ClickException("Comment cancelled.")
    checked_pr(service, owner, repo, number)
    extras = PRExtras(service, owner, repo, attach, token)
    with extras.writing():
        item = service.comment(owner, repo, number, body=extras.append(body) or "")
    safe_echo(comment_url(owner, repo, number, item))


def _validate_pr_comment_history_flags(
    *,
    create_if_none: bool,
    delete_last: bool,
    edit_last: bool,
    yes: bool,
    has_body_source: bool,
    conflicting_options: bool,
) -> None:
    if create_if_none and not edit_last:
        raise click.UsageError("--create-if-none can only be used together with --edit-last.")
    if yes and not delete_last:
        raise click.UsageError("--yes can only be used together with --delete-last.")
    if edit_last and delete_last:
        raise click.UsageError("Specify only one of --edit-last or --delete-last.")
    if delete_last and has_body_source:
        raise click.UsageError("--delete-last cannot be used with --body, --body-file, or --editor.")
    if (edit_last or delete_last) and conflicting_options:
        raise click.UsageError("Comment history flags cannot be used with inline comment, discussion, or web options.")


def _handle_pr_comment_history(
    service: PullRequestService,
    owner: str,
    repo: str,
    number: int,
    body: str | None,
    body_file: str | None,
    editor: bool,
    delete_last: bool,
    create_if_none: bool,
    yes: bool,
) -> None:
    adapter = PullRequestAdapter(service, UserService(service.client))
    comment = adapter.last_owned_comment(owner, repo, number)
    if comment is None and (delete_last or not create_if_none):
        raise click.ClickException("No ordinary pull request comment from the current user was found.")
    if delete_last:
        assert comment is not None
        if not yes and not confirm("Delete your last pull request comment?", default=False):
            raise click.ClickException("Aborted.")
        service.delete_comment(owner, repo, int(comment["id"]))
        safe_echo(f"Deleted last comment on pull request #{number}")
        return
    if editor or (body is None and body_file is None and sys.stdin.isatty()):
        if not editor:
            require_prompt("Use --editor, --body or --body-file.")
        body = edit_text((comment or {}).get("body") or "")
        if body is None:
            raise click.ClickException("Comment edit cancelled.")
    else:
        body = get_body_from_options(body=body, body_file=body_file, editor=False)
    if body is None:
        raise click.UsageError("--body or --body-file is required when not running interactively.")
    if not body.strip():
        raise click.UsageError("Comment body must not be empty.")
    if comment is None:
        item = service.comment(owner, repo, number, body=body) or {}
        safe_echo(comment_url(owner, repo, number, item))
    else:
        service.update_comment(owner, repo, int(comment["id"]), body=body)
        safe_echo(f"Edited last comment on pull request #{number}")


@pr_group.command("review")
@attachment
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-a", "--approve", is_flag=True, help="Approve the pull request. GitCode maps this to its review API.")
@click.option("-b", "--body")
@click.option("-F", "--body-file")
@click.option("-c", "--comment", is_flag=True, help="Leave a review comment.")
@click.option(
    "-r",
    "--request-changes",
    is_flag=True,
    help="Unsupported: no verified request-changes review API. Never posts a fallback comment.",
)
@click.option("--force", is_flag=True, help="Force review handling when supported by GitCode.")
@click.pass_context
def pr_review(
    ctx: click.Context,
    attach: tuple[str, ...],
    repo_name: str | None,
    identifier: str | None,
    approve: bool,
    body: str | None,
    body_file: str | None,
    comment: bool,
    request_changes: bool,
    force: bool,
) -> None:
    selected_modes = [approve, comment, request_changes]
    if sum(1 for selected in selected_modes if selected) != 1:
        raise click.ClickException("Specify exactly one of --approve, --comment, or --request-changes.")
    if request_changes:
        raise unsupported("PR_REVIEW_REQUEST_CHANGES")
    body = get_body_from_options(body=body, body_file=body_file, editor=False)
    if attach:
        if not comment or force:
            raise click.UsageError("--attach requires --comment without --force.")
        checked_target(ctx.obj["app"], repo_name, identifier or "")
    if comment and not body and not attach:
        raise click.ClickException("Body is required when using --comment.")
    if approve and body:
        raise click.ClickException("GitCode review API does not support gh-style approval review body.")

    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    adapter = PullRequestAdapter(service)
    if attach:
        checked_pr(service, owner, repo, number)
    extras = PRExtras(service, owner, repo, attach, app.token)
    with extras.writing():
        result = adapter.review_pr(
            owner,
            repo,
            number,
            approve=approve,
            body=extras.append(body),
            comment=comment,
            request_changes=request_changes,
            force=force,
        )
    if comment:
        safe_echo(
            comment_url(owner, repo, number, result.item)
            if attach
            else f"Posted pull request comment {result.item['id']}"
        )
        return
    safe_echo(f"Reviewed pull request #{number}")


@pr_group.command("reopen")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-c", "--comment")
@click.pass_context
def pr_reopen(ctx: click.Context, repo_name: str | None, identifier: str | None, comment: str | None) -> None:
    if comment is not None and not comment.strip():
        raise click.UsageError("--comment must not be empty.")
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    item = service.update(owner, repo, number, state="open")
    if comment is not None:
        try:
            service.comment(owner, repo, number, body=comment)
        except GCError as exc:
            raise click.ClickException(
                f"Pull request #{number} was reopened, but posting the comment failed: {exc}"
            ) from exc
    safe_echo(f"Reopened pull request #{safe_number(item, number)}")


def _join_edit_values(_ctx, _param, values):
    return ",".join(values) if values else None


@pr_group.command("edit")
@attachment
@click.option("--add-project", multiple=True, help="Add to an organization Kanban by title.")
@click.option("--remove-project", multiple=True, help="Remove from an organization Kanban by title.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-t", "--title")
@click.option("-b", "--body")
@click.option("-F", "--body-file")
@click.option("-B", "--base", help="Unsupported: GitCode does not allow changing a pull request's base branch.")
@click.option("-a", "--add-assignee", multiple=True, callback=_join_edit_values, help="Assign users by login.")
@click.option("-l", "--add-label", multiple=True, callback=_join_edit_values, help="Add labels by name.")
@click.option("-r", "--add-reviewer", multiple=True, callback=_join_edit_values, help="Add approval reviewers.")
@click.option("--remove-assignee", multiple=True, callback=_join_edit_values, help="Unassign users by login.")
@click.option("--remove-label", multiple=True, callback=_join_edit_values, help="Remove labels by name.")
@click.option("--remove-reviewer", multiple=True, callback=_join_edit_values, help="Remove approval reviewers.")
@click.option("-m", "--milestone")
@click.option(
    "--remove-milestone", is_flag=True, help="Currently unsupported: no verified milestone-clearing API contract."
)
@click.pass_context
def pr_edit(
    ctx: click.Context,
    attach: tuple[str, ...],
    add_project: tuple[str, ...],
    remove_project: tuple[str, ...],
    repo_name: str | None,
    identifier: str | None,
    title: str | None,
    body: str | None,
    body_file: str | None,
    base: str | None,
    add_assignee: str | None,
    add_label: str | None,
    add_reviewer: str | None,
    remove_assignee: str | None,
    remove_label: str | None,
    remove_reviewer: str | None,
    milestone: str | None,
    remove_milestone: bool,
) -> None:
    if base is not None:
        raise unsupported("PR_EDIT_BASE")
    if remove_milestone:
        raise unsupported("PR_EDIT_REMOVE_MILESTONE")
    if body is not None and body_file is not None:
        raise click.UsageError("--body and --body-file are mutually exclusive")
    app = ctx.obj["app"]
    if attach or add_project or remove_project:
        checked_target(app, repo_name, identifier or "")
        if title is not None and not title.strip():
            raise click.UsageError("The PR title must not be empty.")
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    if body_file:
        body = read_body_file(body_file)
    append_existing = bool(attach and body is None)
    if attach or add_project or remove_project:
        before = checked_pr(service, owner, repo, number)
        if append_existing:
            body = before.get("body")
            if not isinstance(body, str):
                raise click.UsageError("Cannot verify the existing PR body. Supply --body explicitly.")
    extras = PRExtras(service, owner, repo, attach, app.token, add_project, remove_project)
    if append_existing:
        extras.append_to = number
    if not any(
        [
            title is not None,
            body is not None,
            add_assignee is not None,
            add_label is not None,
            add_reviewer is not None,
            remove_assignee is not None,
            remove_label is not None,
            remove_reviewer is not None,
            milestone is not None,
            remove_milestone,
        ]
    ):
        if add_project or remove_project:
            extras.link(number, changed=False)
            safe_echo(f"Updated projects for pull request #{number}")
            return
        raise click.UsageError("must specify at least one field to edit")
    adapter = PullRequestAdapter(service, UserService(service.client), milestone_service=IssueService(service.client))
    with extras.writing():
        item = adapter.edit_pr(
            owner,
            repo,
            number,
            title=title,
            body=body,
            add_assignee=add_assignee,
            add_label=add_label,
            add_reviewer=add_reviewer,
            remove_assignee=remove_assignee,
            remove_label=remove_label,
            remove_reviewer=remove_reviewer,
            milestone=milestone,
            remove_milestone=remove_milestone,
            **({"prepare_body": extras.append} if attach else {}),
        )
    extras.link(number, changed=True)
    safe_echo(f"Edited pull request #{safe_number(item, number)}")


@pr_group.command("list")
@click.option("--app", callback=reject_option, expose_value=False, help="Unsupported: filter by --author instead.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("-s", "--state")
@click.option("-A", "--author")
@click.option("-B", "--base")
@click.option("-a", "--assignee")
@click.option("-d", "--draft", is_flag=True, default=None)
@click.option("-H", "--head")
@click.option("-l", "--label", "labels", multiple=True)
@click.option("-S", "--search")
@click.option("-L", "--limit", type=int, default=30, show_default=True, help="Maximum number of items to fetch.")
@click.option("-w", "--web", is_flag=True, help="Open the pull requests list in the web browser.")
@click.option("--json", "json_fields", help="Output JSON. Optionally specify comma-separated fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def pr_list(
    ctx: click.Context,
    repo_name: str | None,
    state: str | None,
    author: str | None,
    base: str | None,
    assignee: str | None,
    draft: bool | None,
    head: str | None,
    labels: tuple[str, ...] | None,
    search: str | None,
    limit: int | None,
    web: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    app = ctx.obj["app"]
    owner, repo = resolve_repo(repo_name or app.repo)
    if web:
        open_in_browser(f"https://gitcode.com/{owner}/{repo}/pulls")
        return
    service = PullRequestService(app.client())
    adapter = PullRequestAdapter(service, UserService(service.client))
    search, state, merged_after, merged_before = _extract_search_filters(search, state)
    list_kwargs = {
        "state": state,
        "author": author,
        "base": base,
        "assignee": assignee,
        "draft": draft,
        "head": head,
        "labels": labels,
        "search": search,
        "limit": limit,
    }
    if merged_after is not None:
        list_kwargs["merged_after"] = merged_after
    if merged_before is not None:
        list_kwargs["merged_before"] = merged_before
    items = adapter.list_prs(owner, repo, **list_kwargs)
    if json_fields is not None or jq_query or template:
        items = [summary(item) for item in items]
        selected_collections(
            service,
            owner,
            repo,
            {key.strip() for key in (json_fields or "").split(",")},
            items,
            _normalize_closing_issue,
        )

    def default_formatter(data):
        output = format_pr_list(data)
        if output:
            safe_echo(output)

    output_result(
        items,
        json_fields,
        jq_query,
        template,
        default_formatter=default_formatter,
    )


@pr_group.command("view")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-w", "--web", is_flag=True, help="Open the pull request in the web browser.")
@click.option("-c", "--comments", is_flag=True, help="View pull request comments.")
@click.option("--json", "json_fields", help="Output JSON. Optionally specify comma-separated fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def pr_view(
    ctx: click.Context,
    repo_name: str | None,
    identifier: str | None,
    web: bool,
    comments: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    item = service.get(owner, repo, number)
    if web:
        open_in_browser(item["html_url"])
        return
    output_item = summary(item) if item and (json_fields or jq_query or template) else item
    if json_fields and isinstance(output_item, dict):
        view_collections(service, owner, repo, number, {key.strip() for key in json_fields.split(",")}, output_item)
    if _json_field_requested(json_fields, "closingIssuesReferences"):
        output_item = dict(output_item or {})
        related_issues = service.list_issues(owner, repo, number) or []
        output_item["closingIssuesReferences"] = [_normalize_closing_issue(issue) for issue in related_issues]
    if comments or _json_field_requested(json_fields, "comments"):
        comment_items = service.list_comments(owner, repo, number) or []
        data = dict(output_item) if output_item else {}
        data["comments"] = comment_items

        if comments:

            def default_formatter(data: dict) -> None:
                safe_echo(format_pr_detail(data))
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
        output_item = data
    output_result(
        output_item,
        json_fields,
        jq_query,
        template,
        default_formatter=lambda data: safe_echo(format_pr_detail(data)),
    )


@pr_group.command("create")
@attachment
@click.option("-p", "--project", multiple=True, help="Add the new PR to an organization Kanban by title.")
@click.option(
    "--no-maintainer-edit", is_flag=True, callback=reject_option, expose_value=False, help="Unsupported on GitCode."
)
@click.option("--recover", help="Read title and body from a JSON file. Review with --dry-run before submitting.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("-t", "--title", help="Pull request title.")
@click.option("-b", "--body", help="Pull request description.")
@click.option("-F", "--body-file", help="Read the description from a file or '-' for stdin.")
@click.option("-e", "--editor", is_flag=True, help="Write the title on the first line and the body below it.")
@click.option("-f", "--fill", is_flag=True, help="Use commit info for title and body.")
@click.option("--fill-first", is_flag=True, help="Use first commit info for title and body.")
@click.option("--fill-verbose", is_flag=True, help="Use all commits for body description.")
@click.option("--dry-run", is_flag=True, help="Print the proposed payload without creating a PR.")
@click.option("-B", "--base", help="Branch to merge into.")
@click.option("-H", "--head", help="Source branch, or USER:BRANCH for a same-name fork (default: current branch).")
@click.option("-d", "--draft", is_flag=True, help="Create a draft pull request.")
@click.option("-m", "--milestone", help="Milestone name or number.")
@click.option("-l", "--label", "labels", multiple=True, help="Add labels by name.")
@click.option("-r", "--reviewer", "reviewers", multiple=True, help="Request approval from GitCode users.")
@click.option("-a", "--assignee", "assignees", multiple=True, help="Assign GitCode users by login.")
@click.option("-w", "--web", is_flag=True, help="Open the pull request in the web browser.")
@click.option("--json", "json_fields", help="Output JSON. Optionally specify comma-separated fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-T", "--template", help="Template file to use as the pull request body.")
@click.pass_context
def pr_create(
    ctx: click.Context,
    attach: tuple[str, ...],
    project: tuple[str, ...],
    recover: str | None,
    repo_name: str | None,
    title: str | None,
    body: str | None,
    body_file: str | None,
    editor: bool,
    fill: bool,
    fill_first: bool,
    fill_verbose: bool,
    dry_run: bool,
    base: str | None,
    head: str | None,
    draft: bool,
    milestone: str | None,
    labels: tuple[str, ...] | None,
    reviewers: tuple[str, ...] | None,
    assignees: tuple[str, ...] | None,
    web: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    if sum([fill, fill_first, fill_verbose]) > 1:
        raise click.UsageError("Choose only one of --fill, --fill-first and --fill-verbose.")
    if recover is not None and web:
        raise click.UsageError("--recover cannot be combined with --web.")
    app = ctx.obj["app"]
    if attach or project:
        if web or dry_run:
            raise click.UsageError("--attach and --project cannot be combined with --web or --dry-run.")
        checked_target(app, repo_name)
    owner, repo = resolve_repo(repo_name or app.repo)
    if web:
        open_in_browser(f"https://gitcode.com/{owner}/{repo}/pulls/new")
        return
    if not head:
        head = get_current_git_branch()
        if not head:
            raise click.ClickException("Unable to detect current branch. Use --head.")
    if not base:
        base = get_default_base_branch()

    fill_mode = "verbose" if fill_verbose else "first" if fill_first else "last" if fill else None
    title, body, editor = create_text(title, body, body_file, editor, template, fill_mode, recover, get_fill_info)
    title = prompt_if_missing(title, "Title")
    body = (
        read_template_file(template)
        if template
        else get_body_from_options(body=body, body_file=body_file, editor=editor)
    )
    service = PullRequestService(app.client())
    adapter = PullRequestAdapter(service, UserService(service.client), milestone_service=IssueService(service.client))
    if attach or project:
        check_create(title, base, head, labels)
    extras = PRExtras(service, owner, repo, attach, app.token, project)
    with extras.writing():
        result = adapter.create_pr(
            owner,
            repo,
            title=title,
            body=body,
            base=base,
            head=head,
            draft=draft,
            milestone=milestone,
            labels=labels,
            reviewers=reviewers,
            assignees=assignees,
            dry_run=dry_run,
            **({"prepare_body": extras.append} if attach else {}),
        )
    extras.link_creation(result.item)
    if dry_run:
        safe_echo(json.dumps(result.item or {}, indent=2, sort_keys=True))
        return
    item = created_output(
        with_creation_url(owner, repo, result.item),
        kind="PR",
        json_fields=json_fields,
        jq_query=jq_query,
        project=summary,
        read=lambda number: service.get(owner, repo, number),
        readback_done=milestone is not None or bool(assignees or reviewers),
    )
    output_result(
        item,
        json_fields,
        jq_query,
        None,
        default_formatter=lambda data: safe_echo(creation_url(owner, repo, data)),
    )


@pr_group.command("close")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-c", "--comment")
@click.option("-d", "--delete-branch", is_flag=True, help="Delete the remote branch after closing.")
@click.pass_context
def pr_close(
    ctx: click.Context, repo_name: str | None, identifier: str | None, comment: str | None, delete_branch: bool
) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    number = int(number)
    pr_item = service.get(owner, repo, number) if delete_branch else None
    if comment:
        service.comment(owner, repo, number, body=comment)
    item = service.update(owner, repo, number, state="closed")
    if not isinstance(item, dict) or item.get("state") not in {"closed", "close"}:
        raise click.ClickException("PR close was not confirmed. Verify the remote state before retrying.")
    if delete_branch:
        try:
            branch = delete_head(pr_item)
        except GCError as exc:
            raise click.ClickException(f"PR closed, but branch deletion was not confirmed: {exc}") from None
        safe_echo(f"Deleted remote branch {branch}")
    safe_echo(f"Closed pull request #{safe_number(item, number)}")


@pr_group.command("diff")
@click.option("--allow-escape-sequences", is_flag=True, help="Allow raw terminal controls in diff text and filenames.")
@click.option(
    "--color",
    type=click.Choice(["auto", "always", "never"]),
    default="auto",
    show_default=True,
    help="Color added, removed and hunk lines.",
)
@click.option("-w", "--web", is_flag=True, help="Open the changed files page in the web browser.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("--name-only", is_flag=True, help="Display only names of changed files.")
@click.option(
    "-e",
    "--exclude",
    multiple=True,
    metavar="PATTERN",
    help="With --name-only, omit matching paths or basenames. Use * or ? per component (? matches one code point); "
    "backslash quotes *, ?, [ or ] literally. No character classes or CSV. "
    "Up to 32 patterns, each at most 512 UTF-8 bytes.",
)
@click.option("--patch", is_flag=True, help="Write the mail-format patch to redirected stdout (not a terminal).")
@click.pass_context
def pr_diff(
    ctx: click.Context,
    allow_escape_sequences: bool,
    color: str,
    web: bool,
    repo_name: str | None,
    identifier: str | None,
    name_only: bool,
    patch: bool,
    exclude: tuple[str, ...],
) -> None:
    if (web and (patch or name_only or exclude)) or (patch and color == "always"):
        raise click.UsageError("--web cannot filter output; --patch cannot be colored.")
    if name_only and patch:
        raise click.UsageError("--name-only cannot be used with --patch.")
    if exclude and not name_only:
        raise click.UsageError("--exclude requires --name-only; diff and patch bodies cannot be filtered.")
    patterns = exclude_patterns(exclude)
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    if web:
        open_in_browser(f"https://gitcode.com/{owner}/{repo}/pulls/{int(number)}/files")
        return
    if patch:
        output = click.open_file("-", mode="wb")
        if output.isatty():
            raise click.ClickException("--patch requires redirected stdout; use --patch > review.patch.")
        # A mail patch is data: never strip ANSI bytes or translate newlines.
        output.write(service.patch(owner, repo, int(number)).encode("utf-8"))
        output.flush()
        return
    if name_only:
        files = service.list_files(owner, repo, int(number))
        if not isinstance(files, list):
            raise APIError("Unable to read changed files for this pull request.")
        paths: list[str] = []
        for item in files:
            path = (
                item.get("filename") or item.get("new_path") or item.get("path") or item.get("old_path")
                if isinstance(item, dict)
                else None
            )
            if not isinstance(path, str) or not path:
                raise APIError("Changed file response has no filename.")
            if not patterns or not excluded(path, patterns):
                paths.append(path)
        if paths:
            echo_diff("\n".join(paths), "never", allow_escape_sequences)
        return
    diff_text = service.diff(owner, repo, int(number))
    echo_diff(diff_text, color, allow_escape_sequences)


@pr_group.command("checkout")
@click.option(
    "--worktree", metavar="PATH", help="Create a new linked worktree at PATH without switching this checkout."
)
@click.option("--recurse-submodules", is_flag=True, help="Initialize and update submodules recursively after checkout.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-b", "--branch", help="Local branch name to checkout into.")
@click.option("--detach", is_flag=True, help="Check out the fetched PR head without creating a local branch.")
@click.option("-f", "--force", is_flag=True, help="Reset a matching existing local branch to the fetched PR head.")
@click.pass_context
def pr_checkout(
    ctx: click.Context,
    worktree: str | None,
    recurse_submodules: bool,
    repo_name: str | None,
    identifier: str | None,
    branch: str | None,
    detach: bool,
    force: bool,
) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    item = service.get(owner, repo, int(number))
    if worktree is not None:
        local_branch = add_worktree(item, worktree, branch, detach, force)
    else:
        local_branch = checkout_head(item, branch, detach=detach, force=force)
    if recurse_submodules:
        update_submodules(worktree)
    if worktree is not None:
        safe_echo(f"Checked out pull request #{number} in worktree {worktree}")
        return
    if detach:
        safe_echo(f"Checked out pull request #{number} with detached HEAD")
    else:
        safe_echo(f"Checked out branch {local_branch}")


@pr_group.command("ready")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("--undo", is_flag=True, help="Convert a pull request to draft.")
@click.pass_context
def pr_ready(ctx: click.Context, repo_name: str | None, identifier: str | None, undo: bool) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
    owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
    current = service.get(owner, repo, int(number))
    draft = current.get("draft") if isinstance(current, dict) else None
    if type(draft) is not bool:
        raise click.ClickException("Cannot determine the pull request's draft state; no update was attempted.")
    if draft is undo:
        state = "a draft" if undo else "ready for review"
        safe_echo(f"Pull request #{safe_number(current, number)} is already {state}")
        return
    service.update(owner, repo, int(number), draft=undo)
    try:
        item = service.get(owner, repo, int(number))
    except (GCError, ValueError) as exc:
        raise click.ClickException(
            "The draft-state update may have succeeded, but its result could not be read. "
            "Verify the pull request before retrying."
        ) from exc
    if not isinstance(item, dict) or item.get("draft") is not undo:
        raise click.ClickException(
            "The requested draft state was not confirmed after the update. Verify the pull request before retrying."
        )
    if undo:
        safe_echo(f"Converted pull request #{safe_number(item, number)} to draft")
    else:
        safe_echo(f"Marked pull request #{safe_number(item, number)} as ready for review")


@pr_group.command("update-plan")
@click.option("-R", "--repo", "repo_name", help="Explicit GitCode repository in OWNER/REPO format.")
@click.argument("number", type=click.IntRange(min=1, max=MAX_PR_NUMBER))
@click.pass_context
def pr_update_plan(ctx: click.Context, repo_name: str | None, number: int) -> None:
    """Compare the recorded SHAs of a same-repository open PR (read-only)."""
    app = ctx.obj["app"]
    explicit = repo_name if repo_name is not None else app.repo
    if not explicit:
        raise click.UsageError("Use -R OWNER/REPO to select the repository explicitly.")
    owner, repo = resolve_repo(explicit)
    if repo_name is not None and app.repo is not None and (not app.repo or resolve_repo(app.repo) != (owner, repo)):
        raise click.UsageError("The command and global --repo values disagree.")
    plan = build_update_plan(owner, repo, number, app.token)
    safe_echo(
        redact(
            f"Read-only GitCode PR snapshot: {owner}/{repo}#{number}\n"
            f"Head SHA: {plan.snapshot.head.oid}\n"
            f"Base SHA: {plan.snapshot.base.oid}\n"
            f"Merge base SHA: {plan.merge_base_oid}\n"
            f"Relationship: {plan.relationship}\n"
            "This compares recorded commits, not live branch tips or merge readiness. "
            "This command did not update any branch.",
            app.token,
        )
    )


def _personal_status_target(repo_name: str | None, configured_repo: str | None) -> str | None:
    if "" in (repo_name, configured_repo):
        raise click.UsageError("Expected a repository after --repo.")
    targets = {resolve_repo(value) for value in (repo_name, configured_repo) if value is not None}
    if len(targets) > 1:
        raise click.UsageError("Conflicting repository selectors for personal PR status.")
    return "/".join(targets.pop()) if targets else None


@pr_group.command("status")
@click.option("--json", "json_fields", help="Select comma-separated PR fields for structured output.")
@click.option("-q", "--jq", "jq_query", help="Filter selected JSON using a jq expression.")
@click.option("-t", "--template", help="Format selected JSON using a template.")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.option("-c", "--conflict-status", is_flag=True, help="Read the GitCode conflict check for up to 20 open PRs.")
@click.option("--page", type=click.IntRange(min=1), help="With -c, read only this page of open PRs (default: 1).")
@click.option(
    "--scope",
    "scopes",
    type=click.Choice(SCOPES),
    multiple=True,
    metavar="SCOPE",
    help="Personal GitCode scope across repositories; use -R to restrict it.",
)
@click.pass_context
def pr_status(
    ctx: click.Context,
    repo_name: str | None,
    conflict_status: bool,
    scopes: tuple[str, ...],
    page: int | None,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    if len(scopes) > 1:
        raise click.UsageError("--scope may only be supplied once.")
    scope = scopes[0] if scopes else None
    fields = status_fields(json_fields, jq_query, template, scope, conflict_status, VIEW_FIELDS)

    def show(data):
        keys = list(data) if isinstance(data, dict) else fields
        output_result(data, ",".join(keys), jq_query, template, default_formatter=safe_echo)

    def select(item):
        projected = summary(item)
        projected.update(isDraft=projected["draft"], conflictCheck=item.get("conflict_check"))
        return {key: projected.get(key) for key in fields}

    if page is not None and not conflict_status:
        raise click.UsageError("--page requires --conflict-status (-c).")
    app = ctx.obj["app"]
    if scope is not None:
        if conflict_status:
            raise click.UsageError("--scope cannot be combined with --conflict-status.")
        target = _personal_status_target(repo_name, app.repo)
        canonical, rows = personal_status(app.token, scope, target)
        if fields:
            show([{key: getattr(row, key) for key in fields} for row in rows])
            return
        where = f"in {canonical}" if canonical is not None else "across repositories"
        safe_echo(f"Open pull requests {where} (GitCode scope: {scope})")
        for row in rows:
            safe_echo(f"  {row.repository}#{row.number}\t{row.title}")
        if not rows:
            safe_echo("  No open pull requests in this scope")
        return
    if conflict_status and (repo_name == "" or app.repo == ""):
        raise click.UsageError("A supplied --repo must name a repository.")
    owner, repo = resolve_repo(repo_name or app.repo)
    if conflict_status and repo_name and app.repo and resolve_repo(app.repo) != (owner, repo):
        raise click.UsageError("The command and global --repo values disagree.")
    service = PullRequestService(app.client())
    if fields and not conflict_status:
        adapter = PullRequestAdapter(service, UserService(service.client))
        current, authored, requested = adapter.status_groups(owner, repo, get_current_git_branch())
        selected_collections(
            service,
            owner,
            repo,
            fields,
            ([current] if current else []) + authored + requested,
            _normalize_closing_issue,
        )
        show(
            {
                "currentBranch": select(current) if current else None,
                "createdBy": [select(item) for item in authored],
                "needsReview": [select(item) for item in requested],
            }
        )
        return
    adapter = PullRequestAdapter(service)
    page_number = page or 1
    result = adapter.status(owner, repo, conflict_status=conflict_status, page=page_number)
    if fields:
        selected_collections(service, owner, repo, fields, result.items or [], _normalize_closing_issue)
        show([select(item) for item in result.items or []])
        return
    _show_repository_status(owner, repo, result, conflict_status, page_number)


def _show_repository_status(owner, repo, result, conflict_status, page_number):
    page_label = "first page" if page_number == 1 else f"page {page_number}"
    page_note = f"; {page_label} only, up to 20 PRs" if conflict_status else ""
    safe_echo(f"Open pull requests in {owner}/{repo}  ({result.message}{page_note})")
    if result.items:
        for item in result.items:
            title = item["title"]
            suffix = ""
            if conflict_status:
                # Keep each check on exactly one terminal line despite untrusted PR titles.
                title = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in title)
                suffix = f"\tconflict check: {item['conflict_check']}"
            safe_echo(f"  #{safe_number(item, '?')}\t{item['state']}\t{title}{suffix}")
    else:
        safe_echo(f"  No open pull requests on page {page_number}" if conflict_status else "  No open pull requests")


def _format_audit_abort(number: int | None, skipped: int, total: int, exc: BaseException) -> str:
    if skipped:
        return f"error: aborted audit at #{number}: {skipped} of {total} pull requests not audited ({exc})"
    return f"error: aborted audit at #{number}: {exc}"


@pr_group.command("audit")
@click.option("-R", "--repo", "repo_name", help="Select another repository using the [HOST/]OWNER/REPO format.")
@click.argument("identifier", required=False)
@click.option("-s", "--state", default="open", show_default=True, help="Filter by state: open, closed, merged, all.")
@click.option("-L", "--limit", type=click.IntRange(min=1), default=100, show_default=True, help="Max PRs to audit.")
@click.option(
    "--th1",
    type=click.IntRange(min=0),
    default=100,
    show_default=True,
    help="R3 size threshold (added + removed lines).",
)
@click.option(
    "--th2",
    type=click.IntRange(min=0),
    default=1000,
    show_default=True,
    help="R4 size threshold (added + removed lines).",
)
@click.option("--minutes-keyword", default="评审纪要", show_default=True, help="R4 review-minutes keyword.")
@click.option("--only-fail", is_flag=True, help="Show only pull requests that fail the audit.")
@click.option(
    "--fail-exit",
    is_flag=True,
    help="Exit 1 if any audited PR fails. HTTP 401 aborts the remaining list and exits 1, regardless of this flag.",
)
@click.option("--json", "json_fields", help="Output JSON. Optionally specify comma-separated fields.")
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression.")
@click.option("-t", "--template", help="Format output using a Go template string.")
@click.pass_context
def pr_audit(
    ctx: click.Context,
    repo_name: str | None,
    identifier: str | None,
    state: str | None,
    limit: int | None,
    th1: int,
    th2: int,
    minutes_keyword: str,
    only_fail: bool,
    fail_exit: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
) -> None:
    app = ctx.obj["app"]
    owner, repo = _resolve_pr_repo(repo_name or app.repo, identifier)
    service = PullRequestService(app.client())
    adapter = PullRequestAdapter(service)
    if th1 > th2:
        raise click.UsageError("--th1 must be less than or equal to --th2.")
    minutes_keyword = minutes_keyword.strip()
    if not minutes_keyword:
        raise click.UsageError("--minutes-keyword must not be empty.")
    thresholds = AuditThresholds(th1=th1, th2=th2, minutes_keyword=minutes_keyword)
    results: list[dict] = []
    fatal_error: GCError | None = None
    fatal_number: int | None = None
    audit_total = 0
    if identifier:
        resolved_identifier = resolve_pr_identifier_or_current_branch(identifier)
        owner, repo, number = resolve_pr_arg(resolved_identifier, owner, repo, service)
        results.append(audit_pull_request(service, owner, repo, int(number), thresholds=thresholds))
    else:
        listed_items = adapter.list_prs(
            owner,
            repo,
            state=state,
            author=None,
            base=None,
            assignee=None,
            draft=None,
            head=None,
            labels=None,
            search=None,
            limit=limit,
        )
        candidates = [item for item in listed_items if item.get("number") is not None]
        audit_total = len(candidates)
        for item in candidates:
            number = int(item["number"])
            try:
                results.append(
                    audit_pull_request(service, owner, repo, int(number), listed=item, thresholds=thresholds)
                )
            except GCError as exc:
                results.append(audit_error_result(int(number), exc, listed=item))
                if is_fatal_audit_error(exc):
                    fatal_error = exc
                    fatal_number = number
                    break
    audited = len(results)
    if only_fail:
        results = [item for item in results if not item.get("overall")]

    output_data: dict | list[dict] | None = results if not identifier else (results[0] if results else None)

    def default_formatter(data) -> None:
        if not data:
            return
        output = format_pr_audit_list(data if isinstance(data, list) else [data])
        if output:
            safe_echo(output)

    if output_data is not None:
        output_result(
            output_data,
            json_fields,
            jq_query,
            template,
            default_formatter=default_formatter,
        )
    if fatal_error is not None:
        skipped = max(audit_total - audited, 0)
        safe_echo(_format_audit_abort(fatal_number, skipped, audit_total, fatal_error), err=True)
    if fatal_error is not None or (fail_exit and any(not item.get("overall") for item in results)):
        ctx.exit(1)


pr_group.add_command(pr_list, name="ls")
pr_group.add_command(pr_create, name="new")

set_gc_help(
    pr_group,
    gc_usage="gc pr <command> [flags]",
    gc_command_sections=[
        ("GENERAL COMMANDS", ["audit", "create", "list", "status"]),
        (
            "TARGETED COMMANDS",
            [
                "checkout",
                "checks",
                "close",
                "comment",
                "diff",
                "edit",
                "lock",
                "merge",
                "ready",
                "reopen",
                "revert",
                "review",
                "unlock",
                "update-branch",
                "update-plan",
                "view",
            ],
        ),
    ],
    gc_examples=[
        "gc pr list",
        "gc pr create --fill",
        "gc pr view 123 --web",
    ],
    gc_arguments_help=[
        "Use -R, --repo [HOST/]OWNER/REPO before or after the PR subcommand to select a repository.",
        "A pull request can be supplied as argument by number or by URL.",
        "If omitted on commands that support it, the current branch is used when possible.",
    ],
)

pr_merge.short_help = "Merge a pull request"
pr_merge.help = "Merge a pull request."
pr_comment.short_help = "Add a comment to a pull request"
pr_comment.help = "Add a comment to a pull request. Uploads require an explicit target and a new ordinary comment."
pr_review.short_help = "Add a review to a pull request"
pr_review.help = "Add a review to a pull request. Use --attach only with --comment and an explicit PR target."
pr_reopen.short_help = "Reopen pull request"
pr_reopen.help = "Reopen pull request."
pr_edit.short_help = "Edit pull requests"
pr_edit.help = (
    "Edit a PR. For uploads or board changes use a PR URL or a number with -R. "
    "Files append to the existing description unless a replacement body is supplied. "
    "Board changes run after PR edits, without rollback."
)
pr_list.short_help = "List pull requests in a repository"
pr_list.help = (
    "List pull requests in a repository. JSON uses GitCode numeric IDs. "
    "Mergeable describes conflicts only; missing counts are null. Selecting files, changedFiles, "
    "comments, linked issues or commits makes additional reads for up to 30 distinct PRs."
)
set_gc_help(
    pr_list,
    gc_usage="gc pr list [flags]",
    gc_aliases=["ls"],
    gc_json_fields=VIEW_FIELDS,
    gc_examples=[
        'gc pr list --label "bug"',
        "gc pr list --author monalisa",
        'gc pr list --search "is:open review-requested:@me"',
        "gc pr list --state all",
    ],
)
pr_view.short_help = "View a pull request"
pr_view.help = (
    "View a pull request. JSON uses GitCode numeric IDs. Mergeable describes conflicts only. "
    "Selecting commits, files, comments, linked issues or missing line counts makes additional reads."
)
set_gc_help(pr_view, gc_json_fields=VIEW_FIELDS)
pr_create.short_help = "Create a pull request"
pr_create.help = (
    "Create a pull request. Uploads and board changes require -R. "
    "Board titles are resolved before uploads; linking runs after creation. No automatic rollback."
)
set_gc_help(pr_create, gc_aliases=["new"], gc_json_fields=[*PR_FIELDS, "isDraft"])
pr_close.short_help = "Close pull request"
pr_close.help = "Close pull request."
pr_diff.short_help = "View changes in a pull request"
pr_diff.help = "View changes in a pull request."
pr_checkout.short_help = "Check out a pull request locally"
pr_checkout.help = "Check out a pull request locally."
pr_ready.short_help = "Mark a pull request as ready for review"
pr_ready.help = "Mark a pull request as ready for review."
pr_status.short_help = "Show open pull requests by repository or personal scope"
pr_status.help = (
    "By default, show the first page of open pull requests in the repository. "
    "Use --scope for one authenticated GitCode queue: " + ", ".join(SCOPES) + ". "
    "With --scope, the view is account-wide even in a checkout unless you pass -R OWNER/REPO. "
    "With --json, show currentBranch (unique open head match on the first page), createdBy and needsReview "
    "(first 100 open PRs per query, using GitCode reviewers). With --scope or -c, JSON is a flat list. "
    "Personal --scope supports repository, title and number. Collection fields require at most 30 distinct PRs."
)
set_gc_help(pr_status, gc_json_fields=[*VIEW_FIELDS, "conflictCheck", "repository"])
pr_audit.short_help = "Audit pull requests against merge-readiness rules"
pr_audit.help = (
    "Audit open pull requests against the R1-R4 merge-readiness rules and print a concrete "
    "reason for every failed rule. List-mode errors other than HTTP 401 are recorded per PR "
    "and exit 0 unless --fail-exit is set. HTTP 401 aborts the remaining list and exits 1."
)
set_gc_help(
    pr_audit,
    gc_usage="gc pr audit [<number> | <url>] [flags]",
    gc_json_fields=AUDIT_JSON_FIELDS,
    gc_examples=[
        "gc pr audit -R owner/repo",
        "gc pr audit 1028",
        "gc pr audit --only-fail --json number,verdict,reasons",
    ],
)
