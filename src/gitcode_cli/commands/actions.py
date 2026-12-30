"""Native GitCode Actions, with bounded reads and separate v5 PR gates."""

from __future__ import annotations

import json
from contextlib import closing, contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from unicodedata import category

import click

from .._redact import redact
from ..actions_client import ActionsClient, segment
from ..actions_watch import ACTIVE, MAX_INTERVAL, MAX_TIMEOUT, TERMINAL, watch_run
from ..adapters.action_checks import CHECK_ROW_FIELDS, check_rows, pr_evidence, required_gate, watch_checks
from ..cli_compat import resolve_pr_identifier_or_current_branch
from ..context import AppContext
from ..errors import APIError
from ..formatters import apply_jq, render_template
from ..helptext import GCSectionCommand, GCSectionGroup, set_gc_help
from ..repo import resolve_repo
from ..services.actions import MAX_WORKFLOW_SCAN, SHA_RE, ActionsService, nonnegative, run_time
from ..services.pulls import PullRequestService
from ..utils import confirm, open_in_browser, parse_pr_url
from ._search_filters import _comparison, _date

repo_option = click.option("-R", "--repo", "repo_name", help="[HOST/]OWNER/REPO (defaults to origin).")
page_option = click.option("--page", type=click.IntRange(1), default=1, show_default=True)
limit_option = click.option("-L", "--limit", type=click.IntRange(1, 100), default=20, show_default=True)
offset_option = click.option("--offset", type=click.IntRange(0), default=0, show_default=True)
jq_option = click.option("-q", "--jq", help="Filter selected --json fields with jq; unsafe terminal text is rejected.")
template_option = click.option("-t", "--template", help="Format selected --json fields with the gc template subset.")
_RUN_LIST_FIELDS = {
    "attempt": "attempt",
    "conclusion": None,
    "createdAt": None,
    "databaseId": "workflow_run_id",
    "displayTitle": "title",
    "event": "event",
    "headBranch": "head_branch",
    "headSha": "head_sha",
    "name": "workflow_name",
    "number": "run_number",
    "startedAt": "start_time",
    "status": "status",
    "updatedAt": None,
    "url": None,
    "workflowDatabaseId": "workflow_id",
    "workflowName": "workflow_name",
}
_RUN_VIEW_FIELDS = sorted([*_RUN_LIST_FIELDS, "jobs"])


def _validate_format(selections, jq, template):
    if (jq is not None or template is not None) and (
        not selections or bool(jq) == bool(template) or jq == "" or template == ""
    ):
        raise click.UsageError("Use --json with one nonempty --jq or --template.")


def _project_run(row: dict, fields: tuple[str, ...], *, strict: bool) -> dict:
    result = {}
    for field in fields:
        if field == "jobs":
            result[field] = row["jobs"]
            continue
        source = _RUN_LIST_FIELDS[field]
        if source is None:
            result[field] = None
            continue
        value = row.get(source)
        if field == "startedAt":
            stamp = run_time(value)
            value = stamp.isoformat().replace("+00:00", "Z") if stamp else None
        valid = nonnegative(value) if field in {"number", "attempt"} else isinstance(value, str) and bool(value)
        if (
            strict
            and field in {"headSha", "attempt", "workflowName", "status", "databaseId"}
            and (not valid or isinstance(value, str) and not value.strip())
        ):
            raise APIError(f"Missing or invalid {field} in Actions run detail.")
        result[field] = value if valid else None
    return result


@contextmanager
def _open_service(owner: str, repo: str, token: str):
    with closing(ActionsClient(token)) as client:
        yield ActionsService(client, owner, repo)


def _service(ctx: click.Context, repo_name: str | None):
    app: AppContext = ctx.obj["app"]
    return _open_service(*resolve_repo(repo_name or app.repo), app.token)


def _actions_web(ctx: click.Context, repo_name: str | None, kind: str) -> None:
    if any(
        ctx.get_parameter_source(k) != click.core.ParameterSource.DEFAULT
        for k in ctx.params
        if k not in {"web", "repo_name", "run_id", "selector"}
    ):
        raise click.UsageError("--web accepts only a run ID or workflow selector and --repo.")
    app: AppContext = ctx.obj["app"]
    owner, repo = resolve_repo(repo_name or app.repo)
    if repo_name and app.repo and resolve_repo(app.repo) != (owner, repo):
        raise click.UsageError("Conflicting global and command-level repository selectors.")
    url = f"https://gitcode.com/{segment(owner)}/{segment(repo)}/actions"
    if redact(url, app.token) != url:
        raise APIError("Unsafe Actions URL.")
    click.echo(f"No verified {kind} detail URL; opening the repository Actions page instead.", err=True)
    open_in_browser(url)


def _show(ctx: click.Context, value: dict | list, *, exact_fields: tuple[str, ...] = ()):
    # Escaped JSON (including log lines) is intentional: never interpret terminal controls or
    # emit the request credential if a workflow or an upstream error reflects it in output.
    def scrub(item: Any, field: str | None = None) -> Any:
        if isinstance(item, str):
            safe = redact(item, ctx.obj["app"].token)
            if field in exact_fields and safe != item:
                raise APIError("Cannot safely display Actions snapshot identity or status.")
            return safe
        if isinstance(item, list):
            return [scrub(v) for v in item]
        if isinstance(item, dict):
            return {k: scrub(v, k) for k, v in item.items()}
        return item

    data = scrub(value)
    if ctx.params.get("template"):
        text = render_template(data, ctx.params["template"], implicit_rows=True)
    elif ctx.params.get("jq"):
        try:
            results = apply_jq(data, ctx.params["jq"])
        except (click.ClickException, ValueError):
            raise APIError("Actions jq failed; verify jq is installed and check the expression.") from None
        text = "".join((v if isinstance(v, str) else json.dumps(v, ensure_ascii=True)) + "\n" for v in results)
    else:
        click.echo(json.dumps(data, indent=2, ensure_ascii=True))
        return
    if any(c not in "\n\t" and category(c) in {"Cc", "Cf", "Cs"} for c in text):
        raise APIError("Unsafe control character in Actions formatted output.")
    click.echo(redact(text, ctx.obj["app"].token), nl=False)


@click.group(cls=GCSectionGroup, short_help="Inspect or manage GitCode Actions runs")
def run():
    """Inspect, rerun, or stop GitCode Actions runs. Inspect jobs and step logs."""


@run.command("list")
@repo_option
@page_option
@limit_option
@click.option("-a", "--all", is_flag=True, expose_value=False, help="No workflow state filter (already the default).")
@click.option("-b", "--branch")
@click.option("-u", "--user", help="Triggering GitCode username (executor).")
@click.option("-c", "--commit", help="Full SHA; scan up to 500 server-filtered runs before paging matches.")
@click.option("--created", help="Approximate by UTC start date: YYYY-MM-DD, comparison or inclusive A..B (≤500 runs).")
@click.option("-w", "--workflow", help="GitCode workflow ID.")
@click.option("--workflow-name", help="GitCode workflow name filter, instead of --workflow ID.")
@click.option("-e", "--event", type=click.Choice(["MR", "Push", "Manual"]))
@click.option("-s", "--status", help="GitCode status, e.g. FAILED.")
@click.option("--pr", type=click.IntRange(1), help="PR number, not database ID.")
@click.option("--json", "selections", multiple=True, metavar="FIELDS", help="Select fields from this page of runs.")
@jq_option
@template_option
@click.pass_context
def run_list(
    ctx,
    repo_name,
    page,
    limit,
    branch,
    user,
    commit,
    created,
    workflow,
    workflow_name,
    event,
    status,
    pr,
    selections,
    jq,
    template,
):
    """List one page of runs, with a continuation page when available.

    JSON uses GitCode statuses and string IDs. name and workflowName both use
    workflow_name; displayTitle uses title. conclusion, createdAt, updatedAt and
    url are null. startedAt is UTC start time. Missing fields such as attempt
    are null; use run view for the current attempt.
    """
    _validate_format(selections, jq, template)
    date_filter = _comparison(created, _date) if created is not None else None
    if commit is not None and not SHA_RE.fullmatch(commit):
        raise click.UsageError("--commit requires a full hexadecimal commit SHA.")
    if workflow is not None and workflow_name is not None:
        raise click.UsageError("Choose --workflow or --workflow-name.")
    if any(v is not None and not v.strip() for v in (user, workflow_name)):
        raise click.UsageError("Supply nonempty user and workflow name filters.")
    fields = ()
    if selections:
        fields = tuple(field.strip() for field in selections[0].split(","))
        if (
            len(selections) != 1
            or len(set(fields)) != len(fields)
            or any(key not in _RUN_LIST_FIELDS for key in fields)
        ):
            raise click.UsageError("Use --json once, with distinct fields from: " + ", ".join(_RUN_LIST_FIELDS))
    with _service(ctx, repo_name) as svc:
        filters = {
            "branch": branch,
            "workflow_id": workflow,
            "workflow_name": workflow_name,
            "executor": user,
            "event": event,
            "status": status,
            "pull_request_id": pr,
        }
        if commit or date_filter:
            result = svc.filtered_runs(commit, date_filter, page, limit, **filters)
        else:
            result = svc.page("runs", page, limit, **filters)
    if not fields:
        _show(ctx, result)
        return
    _show(ctx, [_project_run(row, fields, strict=False) for row in result["workflow_runs"]])


run.add_command(run_list, "ls")
set_gc_help(run_list, gc_json_fields=list(_RUN_LIST_FIELDS), gc_aliases=["ls"])


def _exit_for_run(ctx: click.Context, detail: dict) -> None:
    if ctx.params.get("exit_status"):
        status = detail.get("status")
        if status not in ACTIVE and status not in TERMINAL:
            raise APIError("Missing or unrecognized GitCode run status.")
        if status == "IGNORED":
            ctx.exit(3)
        if status in {"FAILED", "CANCELED"}:
            ctx.exit(1)


def _run_view_json(
    ctx: click.Context,
    repo_name: str | None,
    run_id: str,
    attempt: int | None,
    commit: str | None,
    selections: tuple[str, ...],
) -> None:
    fields = tuple(field.strip() for field in selections[0].split(","))
    if len(selections) != 1 or len(set(fields)) != len(fields) or any(f not in _RUN_VIEW_FIELDS for f in fields):
        raise click.UsageError("Use --json once, with distinct fields from: " + ", ".join(_RUN_VIEW_FIELDS))
    incompatible = ("job_id", "log_requested", "step", "with_steps", "offset", "limit", "sort")
    if any(ctx.get_parameter_source(k) != click.core.ParameterSource.DEFAULT for k in incompatible):
        raise click.UsageError("--json selects run metadata; omit job, step, log, sort and pagination options.")
    if commit is not None and not SHA_RE.fullmatch(commit):
        raise click.UsageError("--commit requires a full hexadecimal commit SHA.")
    global_repo = ctx.obj["app"].repo
    if global_repo is not None and repo_name is not None and resolve_repo(repo_name) != resolve_repo(global_repo):
        raise click.UsageError("Conflicting global and command-level repository selectors.")
    with _service(ctx, repo_name) as svc:
        # One response supplies both the identity checks and the output; do not fetch jobs, logs or a newer attempt.
        detail = svc.run_with_jobs(run_id, attempt, commit) if "jobs" in fields else svc.pin(run_id, attempt, commit)
    _show(ctx, _project_run(detail, fields, strict=True), exact_fields=(*fields, "id", "status"))
    _exit_for_run(ctx, detail)


@run.command("view")
@click.argument("run_id")
@repo_option
@click.option("-w", "--web", is_flag=True, help="Open the repository Actions page; no direct run link.")
@click.option(
    "-a", "--attempt", type=click.IntRange(0), help="Require this current attempt; historical lookup unavailable."
)
@click.option("--commit", help="Require this full head commit SHA.")
@click.option("-j", "--job", "job_id", help="Inspect one job's steps instead of listing jobs.")
@click.option("--log", "log_requested", is_flag=True, help="Read a page of one step log (requires --job and --step).")
@click.option(
    "--log-failed", is_flag=True, help="One log page per FAILED step (up to 16); optionally restrict by --job."
)
@click.option("--step", help="Step run ID for --log.")
@click.option(
    "-v", "--verbose", "--with-steps", "with_steps", is_flag=True, help="Show jobs and steps in one bounded snapshot."
)
@click.option("--exit-status", is_flag=True, help="Exit 1 for FAILED/CANCELED, 3 for IGNORED; active runs return 0.")
@jq_option
@template_option
@offset_option
@limit_option
@click.option("--sort", type=click.Choice(["asc", "desc"]), default="asc")
@click.option(
    "--json", "selections", multiple=True, metavar="FIELDS", help="Select metadata from one current run detail."
)
@click.pass_context
def run_view(
    ctx,
    repo_name,
    run_id,
    web,
    attempt,
    commit,
    job_id,
    log_requested,
    log_failed,
    step,
    with_steps,
    offset,
    limit,
    sort,
    selections,
    exit_status,
    jq,
    template,
):
    """Show the current run/attempt and jobs, one job's steps, or a bounded log page.

    JSON name and workflowName use workflow_name; displayTitle uses title.
    Native status and string IDs are preserved. conclusion, createdAt, updatedAt
    and url are null. startedAt uses UTC. jobs contains native stage/job/step
    labels (up to 100 jobs and 100 steps), or null when stages are unavailable.
    Missing optional data is null; invalid identity, workflowName or status fails
    when selected.
    """
    if web:
        segment(run_id)
        _actions_web(ctx, repo_name, "run")
        return
    _validate_format(selections, jq, template)
    if log_failed and (selections or log_requested or step is not None or with_steps):
        raise click.UsageError("--log-failed cannot be combined with --json, --log, --step or --verbose.")
    if selections:
        _run_view_json(ctx, repo_name, run_id, attempt, commit, selections)
        return
    if with_steps and ctx.get_parameter_source("sort") != click.core.ParameterSource.DEFAULT:
        raise click.UsageError("--sort controls log direction, not --with-steps display order.")
    if with_steps and commit is not None and not SHA_RE.fullmatch(commit):
        raise click.UsageError("--commit requires a full hexadecimal commit SHA.")
    if with_steps and (job_id is not None or log_requested or step is not None):
        raise click.UsageError("--with-steps cannot be combined with --job, --log or --step.")
    if (log_requested and not (job_id and step)) or (not log_requested and step):
        raise click.UsageError("--log needs --job and --step; --step requires --log.")
    if sort != "asc" and not (log_requested or log_failed):
        raise click.UsageError("--sort desc applies only to --log or --log-failed.")
    with _service(ctx, repo_name) as svc:
        if with_steps:
            snapshot = svc.job_snapshot(run_id, attempt, commit, offset, limit, include_status=exit_status)
            _show(
                ctx,
                snapshot,
                exact_fields=("workflow_run_id", "head_sha", "id", "status"),
            )
            _exit_for_run(ctx, snapshot["run"])
            return
        pinned = svc.pin(run_id, attempt, commit)
        if log_failed:
            extra = svc.failed_logs(run_id, job_id, offset, limit, sort)
        elif job_id:
            job = svc.job(run_id, job_id)
            extra = svc.logs(run_id, job, step, offset, limit, sort) if step else svc.steps(job, offset, limit)
        else:
            extra = svc.jobs(run_id, offset, limit)
        latest = svc.pin(run_id, pinned["attempt"], pinned["head_sha"])
        _show(ctx, {"run": latest, **extra})
        _exit_for_run(ctx, latest)


set_gc_help(run_view, gc_json_fields=_RUN_VIEW_FIELDS)


@run.command("watch")
@click.argument("run_id")
@repo_option
@click.option(
    "-i",
    "--interval",
    type=click.IntRange(1, MAX_INTERVAL),
    default=3,
    show_default=True,
    help="Seconds between run-detail reads.",
)
@click.option(
    "--timeout",
    type=click.IntRange(1, MAX_TIMEOUT),
    default=300,
    show_default=True,
    help="Local watch deadline in seconds; never cancels the remote run.",
)
@click.option("--exit-status", is_flag=True, help="Return nonzero for FAILED or CANCELED (IGNORED is always nonzero).")
@click.option(
    "--compact", is_flag=True, help="Show up to 100 active, failed or canceled steps per update; null if unavailable."
)
@click.pass_context
def run_watch(ctx: click.Context, repo_name, run_id, interval, timeout, exit_status, compact):
    """Watch one explicit run ID. Exit 0 means a terminal state was observed, not that PR checks passed.

    Use --exit-status to also return nonzero for FAILED or CANCELED.
    """
    app: AppContext = ctx.obj["app"]
    owner, repo = resolve_repo(repo_name or app.repo)

    def compact_progress(event: dict) -> None:
        steps = event["steps"]
        if steps is None:
            click.echo(f"Run status: {event['status']}; step data unavailable.", err=True)
            return
        click.echo(f"Run status: {event['status']}", err=True)
        for step in steps:
            label = redact(f"{step['job_id']}: {step['name']}", app.token)
            click.echo(f"  {step['status']} {json.dumps(label, ensure_ascii=True)}", err=True)
        if event.get("steps_truncated"):
            click.echo("  Showing the first 100 relevant steps.", err=True)

    try:
        result = watch_run(
            partial(_open_service, owner, repo, app.token),
            run_id,
            interval,
            timeout,
            lambda status: click.echo(f"Run status: {status}", err=True),
            compact_progress=compact_progress if compact else None,
        )
    except KeyboardInterrupt:
        click.echo("Watch interrupted locally; no stop request was sent.", err=True)
        return ctx.exit(130)
    _show(ctx, result)
    if result["status"] == "IGNORED":
        ctx.exit(3)
    if exit_status and result["status"] in {"FAILED", "CANCELED"}:
        ctx.exit(1)


@run.command("rerun")
@click.argument("run_id")
@repo_option
@click.option("--attempt", type=click.IntRange(0), required=True, help="Expected current attempt.")
@click.option("--commit", required=True, help="Expected full commit SHA.")
@click.option("--job-run-id", multiple=True, help="Retry an explicitly observed failed job-run ID (repeatable).")
@click.option("-j", "--job", multiple=True, help="Retry one failed job ID, verified against execution and steps.")
@click.option("--failed", is_flag=True, help="Retry all verified FAILED jobs (1–100); no dependent-job guarantee.")
@click.pass_context
def run_rerun(ctx, repo_name, run_id, attempt, commit, job_run_id, job, failed):
    """Request one rerun. Without --job-run-id, --job or --failed, reruns the ENTIRE run."""
    if sum((bool(job_run_id), len(job), failed)) > 1:
        raise click.UsageError("Choose only one of --job-run-id, --job and --failed.")
    if not SHA_RE.fullmatch(commit):
        raise click.UsageError("--commit requires a full hexadecimal commit SHA.")
    with _service(ctx, repo_name) as svc:
        _show(ctx, svc.rerun(run_id, attempt, commit, job_run_id, failed=failed, job=job[0] if job else None))


@run.command("cancel")
@click.argument("run_id")
@repo_option
@click.option("--attempt", type=click.IntRange(0), required=True, help="Expected current attempt.")
@click.option("--commit", required=True, help="Expected full commit SHA.")
@click.option("--yes", is_flag=True, help="Explicitly authorize sending one stop request without prompting.")
@click.pass_context
def run_cancel(ctx, repo_name, run_id, attempt, commit, yes):
    """Request one GitCode stop, then check whether the same run attempt is CANCELED."""
    if not SHA_RE.fullmatch(commit):
        raise click.UsageError("--commit requires a full hexadecimal commit SHA.")
    with _service(ctx, repo_name) as svc:
        svc.client.require_token()  # Missing credentials must not cause even a read.
        if not yes:
            target = f"{svc.owner}/{svc.repo}, run {run_id}, attempt {attempt}, commit {commit}"
            safe_target = json.dumps(redact(target, ctx.obj["app"].token), ensure_ascii=True)
            confirm(f"Stop {safe_target}? GitCode cannot atomically pin the attempt on stop", abort=True, err=True)
        result = svc.cancel(run_id, attempt, commit)
    _show(ctx, result)
    if result["result"] == "requested_not_confirmed":
        ctx.exit(3)


@click.group(cls=GCSectionGroup, short_help="Inspect or dispatch GitCode workflows")
def workflow():
    """List or view workflow definitions, or explicitly dispatch GitCode workflows."""


WORKFLOW_LIST_FIELDS = {"id": "workflow_id", "name": "name", "path": "file_path", "state": "state"}


def _workflow_definition_row(row: dict, fields: tuple[str, ...]) -> dict[str, str]:
    projected = {}
    for field in fields:
        value = row.get(WORKFLOW_LIST_FIELDS[field])
        if not isinstance(value, str) or not value.strip():
            raise APIError(f"Workflow definition has a missing or invalid {field}.")
        projected[field] = value
    return projected


@workflow.command("list")
@repo_option
@page_option
@limit_option
@click.option("--json", "selections", multiple=True, metavar="FIELDS", help="Select workflow definition fields.")
@click.option(
    "-a", "--all", is_flag=True, expose_value=False, help="Include disabled workflows (already the GitCode default)."
)
@jq_option
@template_option
@click.pass_context
def workflow_list(ctx, repo_name, page, limit, selections, jq, template):
    """List one page of workflow definitions, not runs."""
    _validate_format(selections, jq, template)
    fields = ()
    if selections:
        fields = tuple(field.strip() for field in selections[0].split(","))
        if (
            len(selections) != 1
            or len(set(fields)) != len(fields)
            or any(k not in WORKFLOW_LIST_FIELDS for k in fields)
        ):
            raise click.UsageError("Use --json once, with distinct fields from: " + ", ".join(WORKFLOW_LIST_FIELDS))
        global_repo = ctx.obj["app"].repo
        if global_repo and repo_name and resolve_repo(repo_name) != resolve_repo(global_repo):
            raise click.UsageError("Conflicting global and workflow list repository targets.")
    with _service(ctx, repo_name) as svc:
        result = svc.page("workflows", page, limit)
    if not fields:
        _show(ctx, result)
        return
    _show(ctx, [_workflow_definition_row(row, fields) for row in result["workflows"]], exact_fields=fields)


workflow.add_command(workflow_list, "ls")
set_gc_help(workflow_list, gc_json_fields=list(WORKFLOW_LIST_FIELDS), gc_aliases=["ls"])


@workflow.command("view")
@click.argument("selector")
@repo_option
@click.option("-w", "--web", is_flag=True, help="Open the repository Actions page; no direct workflow link.")
@click.option("--scan-limit", type=click.IntRange(1, MAX_WORKFLOW_SCAN), default=100, show_default=True)
@click.option(
    "-y",
    "--yaml",
    "show_yaml",
    is_flag=True,
    help="Print the file at the currently registered public workflow path at --ref; not historic workflow identity.",
)
@click.option(
    "-r", "--ref", "refs", multiple=True, metavar="COMMIT", help="With --yaml only: a full, nonzero SHA-1 commit."
)
@click.pass_context
def workflow_view(ctx, repo_name, selector, scan_limit, show_yaml, refs, web):
    """Find exact workflow metadata by ID, name, or filename. YAML requires an explicit repository and commit."""
    if web:
        if not selector.strip() or not selector.isprintable():
            raise click.UsageError("Supply a nonempty workflow selector.")
        _actions_web(ctx, repo_name, "workflow")
        return
    if show_yaml or refs:
        from ..workflow_yaml_view import read_workflow_yaml, yaml_target  # noqa: PLC0415

        if not show_yaml or len(refs) != 1:
            raise click.UsageError("Use --yaml together with exactly one --ref COMMIT.")
        app: AppContext = ctx.obj["app"]
        owner, repo, commit = yaml_target(repo_name, app.repo, refs[0], app.token)
        # The v8 client authenticates via a query parameter: do not use its credentialed path for YAML.
        with _open_service(owner, repo, "") as svc:
            row = svc.workflow(selector, scan_limit, unique_path=True)
        read_workflow_yaml(owner, repo, commit, row["file_path"], app.token)
        return
    with _service(ctx, repo_name) as svc:
        _show(ctx, svc.workflow(selector, scan_limit))


def _input_text(source: str) -> str:
    try:
        with click.open_file(source, "rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise click.UsageError("Workflow input exceeds 64 KiB.")
        return raw.decode("utf-8")
    except (OSError, UnicodeError, ValueError):
        raise click.UsageError("Cannot read workflow input as UTF-8.") from None


def _input_object(pairs: list[tuple[str, str]]) -> dict[str, str]:
    if len(dict(pairs)) != len(pairs) or any(not k.strip() or not isinstance(v, str) for k, v in pairs):
        raise click.UsageError("Use distinct nonempty workflow input names and string values.")
    return dict(pairs)


def _dispatch_inputs(raw_fields, fields, from_json) -> dict[str, str]:
    if from_json:
        if raw_fields or fields:
            raise click.UsageError("--json cannot be combined with --field or --raw-field.")
        try:
            inputs = json.loads(_input_text("-"), object_pairs_hook=_input_object)
            if not isinstance(inputs, dict):
                raise ValueError
            json.dumps(inputs, ensure_ascii=False).encode("utf-8")
        except (ValueError, RecursionError):
            raise click.UsageError("Supply a UTF-8 JSON object of string inputs on stdin.") from None
        return inputs
    pairs = []
    stdin_used = False
    for expand, entries in ((False, raw_fields), (True, fields)):
        for item in entries:
            name, sep, value = item.partition("=")
            if not sep:
                raise click.UsageError("Use name=value for workflow inputs.")
            if expand and value.startswith("@"):
                if value == "@-" and stdin_used:
                    raise click.UsageError("Read stdin only once.")
                stdin_used |= value == "@-"
                value = _input_text(value[1:])
            pairs.append((name, value))
    return _input_object(pairs)


@workflow.command("run")
@click.argument("workflow_id")
@repo_option
@click.option("-r", "--ref", required=True, help="Exact branch or tag to dispatch.")
@click.option("-f", "--raw-field", multiple=True, help="String input name=value; repeat for distinct inputs.")
@click.option("-F", "--field", multiple=True, help="String name=value; @file or @- reads UTF-8 (≤64 KiB).")
@click.option("--json", "from_json", is_flag=True, help="Read a JSON object of string inputs from stdin (≤64 KiB).")
@click.pass_context
def workflow_run(ctx, repo_name, workflow_id, ref, raw_field, field, from_json):
    """Dispatch once by workflow ID or YAML filename. No default branch is assumed."""
    inputs = _dispatch_inputs(raw_field, field, from_json)
    with _service(ctx, repo_name) as svc:
        _show(ctx, svc.dispatch(workflow_id, ref, inputs))


def _checks_target(app: AppContext, repo_name: str | None, identifier: str | None) -> tuple[str, str, int]:
    if repo_name and app.repo and resolve_repo(repo_name) != resolve_repo(app.repo):
        raise click.UsageError("Conflicting global and PR checks repository targets.")
    explicit = repo_name or app.repo
    value = resolve_pr_identifier_or_current_branch(identifier)
    target = parse_pr_url(value) if identifier else None
    if target:
        owner, repo, value = target
        if explicit and resolve_repo(explicit) != (owner, repo):
            raise click.UsageError("Pull request URL conflicts with --repo.")
    else:
        owner, repo = resolve_repo(explicit)
    if identifier is None or not value.isdecimal():
        if not value.strip() or value.startswith("-") or not value.isprintable() or (app.token and app.token in value):
            raise click.UsageError("Invalid pull request branch.")
        with closing(app.client()) as client:
            items = PullRequestService(client).list(owner, repo, state="open", head=value, per_page=100)
        if not isinstance(items, list) or len(items) >= 100:
            raise APIError("Incomplete PR branch lookup; supply an explicit PR number.")
        matches = [
            row.get("number")
            for row in items
            if isinstance(row, dict) and isinstance(row.get("head"), dict) and row["head"].get("ref") == value
        ]
        if len(matches) != 1:
            raise APIError("Expected one open PR for this branch; supply an explicit PR number.")
        value = str(matches[0])
    if not value.isdecimal() or len(value) > 20 or int(value) < 1:
        raise click.UsageError("Expected a positive PR number.")
    return owner, repo, int(value)


def _show_checks(ctx, result, fields, required):
    outcome = result["outcome"]
    code = {"observed_completed": 0, "failed_or_canceled": 1, "ci_gate_not_passed": 1, "pending": 8}.get(outcome, 3)
    if required:
        gate = required_gate(result)
        if gate is None:
            click.echo(
                "No verified required pipeline gate for this PR head; individual requirements are unavailable.",
                err=True,
            )
            return ctx.exit(3)
        if fields:
            _show(ctx, [{field: gate.get(field) for field in fields}])
        else:
            _show(ctx, {"required_gate": gate, "outcome": outcome, "head_sha": result["head_sha"]})
    elif not fields:
        _show(ctx, result)
    else:
        rows = check_rows(result, fields)
        if rows is not None:
            _show(ctx, rows)
    if (fields or required) and code:
        click.echo(f"PR checks: {outcome}. Omit --json and --required for the full evidence report.", err=True)
    ctx.exit(code)


@click.command("checks", cls=GCSectionCommand, short_help="Report GitCode CI evidence for a pull request")
@click.argument("identifier", required=False, metavar="[NUMBER|URL|BRANCH]")
@repo_option
@click.option("--scan-limit", type=click.IntRange(1, 100), default=100, show_default=True)
@click.option("--json", "selections", multiple=True, metavar="FIELDS", help="Select fields for observed workflow runs.")
@jq_option
@template_option
@click.option(
    "--required", is_flag=True, help="Show only the aggregate required v5 CI gate; no per-workflow requirement data."
)
@click.option("--watch", is_flag=True, help="Poll pending checks on the same PR head; print only the final snapshot.")
@click.option("--fail-fast", is_flag=True, help="Stop watching on the first observed failure or cancellation.")
@click.option(
    "-i",
    "--interval",
    type=click.IntRange(1, MAX_INTERVAL),
    default=10,
    show_default=True,
    help="Watch interval in seconds.",
)
@click.option(
    "--timeout",
    type=click.IntRange(1, MAX_TIMEOUT),
    default=300,
    show_default=True,
    help="Local watch deadline in seconds.",
)
@click.option("-w", "--web", is_flag=True, help="Open the GitCode PR page in a browser.")
@click.pass_context
def pr_checks(
    ctx, identifier, repo_name, scan_limit, selections, jq, template, required, watch, fail_fast, interval, timeout, web
):
    """Report v5 gates separately from observed exact-head v8 runs (not a merge decision).

    Defaults to the current branch. Exit 8 means pending; 3 means insufficient evidence.
    Filtering changes display only. Bucket classifies native workflow status; pass means COMPLETED.
    """
    _validate_format(selections, jq, template)
    if not watch and (
        fail_fast
        or any(ctx.get_parameter_source(k) != click.core.ParameterSource.DEFAULT for k in ("interval", "timeout"))
    ):
        raise click.UsageError("--fail-fast, --interval and --timeout require --watch.")
    if web and (watch or required or selections):
        raise click.UsageError("--web cannot be combined with --watch, --required or --json.")
    fields = ()
    if selections:
        fields = tuple(field.strip() for field in selections[0].split(","))
        if (
            len(selections) != 1
            or len(set(fields)) != len(fields)
            or any(key not in CHECK_ROW_FIELDS for key in fields)
        ):
            raise click.UsageError("Use --json once, with distinct fields from: " + ", ".join(CHECK_ROW_FIELDS))
    app = ctx.obj["app"]
    owner, repo, number = _checks_target(app, repo_name, identifier)
    if web:
        url = f"https://gitcode.com/{owner}/{repo}/pulls/{number}"
        if redact(url, app.token) != url:
            raise APIError("Unsafe PR URL.")
        open_in_browser(url)
        return

    def observe(guard=None):
        with _open_service(owner, repo, app.token) as svc:
            svc.before_read = guard
            return pr_evidence(svc, number, scan_limit)

    try:
        result = (
            watch_checks(
                observe, interval, timeout, fail_fast, lambda state: click.echo(f"PR checks: {state}", err=True)
            )
            if watch
            else observe()
        )
    except KeyboardInterrupt:
        return ctx.exit(130)
    _show_checks(ctx, result, fields, required)


set_gc_help(pr_checks, gc_json_fields=list(CHECK_ROW_FIELDS))


@run.command("artifacts")
@click.argument("run_id")
@repo_option
@page_option
@limit_option
@click.option("-a", "--attempt", type=click.IntRange(1), help="Expected current attempt.")
@click.option("--commit", help="Expected full head commit SHA.")
@click.pass_context
def run_artifacts(ctx, repo_name, run_id, page, limit, attempt, commit):
    """List one bounded page of run artifacts, without any download URLs."""
    from ..services.actions_artifacts import ActionsArtifactService  # noqa: PLC0415

    with _service(ctx, repo_name) as svc:
        _show(ctx, ActionsArtifactService(svc).list(run_id, page, limit, attempt, commit))


@run.command("download")
@click.argument("run_id")
@repo_option
@click.option("--artifact-id", multiple=True, help="Select one exact artifact ID instead of --name.")
@click.option("-n", "--name", multiple=True, help="Exact artifact name; repeat with --dir.")
@click.option("-p", "--pattern", multiple=True, help="Case-sensitive name glob; repeat with --dir.")
@click.option(
    "-D",
    "--dir",
    "directory",
    type=click.Path(file_okay=False, path_type=Path),
    help="Extract into a new private directory, without overwriting.",
)
@click.option("-a", "--attempt", type=click.IntRange(1), required=True, help="Observed current attempt (only 1).")
@click.option("--commit", required=True, help="Expected full head commit SHA.")
@click.option(
    "-O",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    help="New ZIP file under an existing safe local directory; never overwritten or extracted.",
)
@click.pass_context
def run_download(ctx, repo_name, run_id, artifact_id, name, pattern, attempt, commit, output, directory):
    """Save a ZIP with -O or extract a verified batch with -D (POSIX).

    With -D, omit selectors for all artifacts, or select by names and globs.
    A single exact name extracts directly; otherwise each artifact gets a subdirectory.
    Limit: 20 archives, 512 MiB compressed and expanded, 4096 files/directories.
    """
    from ..services.actions_artifacts import ActionsArtifactService  # noqa: PLC0415

    if directory is not None:
        if output is not None or artifact_id:
            raise click.UsageError("--dir cannot be combined with --output or --artifact-id.")
        with _service(ctx, repo_name) as svc:
            _show(ctx, ActionsArtifactService(svc).download_batch(run_id, attempt, commit, directory, name, pattern))
        return
    if output is None or pattern:
        raise click.UsageError("Choose --output for one ZIP or --dir for batch extraction and --pattern.")
    if len(artifact_id) + len(name) != 1:
        raise click.UsageError("Specify exactly one --artifact-id or --name, once.")
    with _service(ctx, repo_name) as svc:
        _show(
            ctx,
            ActionsArtifactService(svc).download(
                run_id, artifact_id[0] if artifact_id else None, attempt, commit, output, name=name[0] if name else None
            ),
        )


run_group = run
workflow_group = workflow
