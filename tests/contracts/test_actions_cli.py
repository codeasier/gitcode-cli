"""No sockets: verify paths, provenance, read/write semantics and single submission using a mock transport."""

from __future__ import annotations

import json
from inspect import signature
from unittest.mock import MagicMock

import httpx
import pytest
from click.testing import CliRunner

from gitcode_cli.actions_client import MAX_RESPONSE, ActionsClient
from gitcode_cli.cli import main
from gitcode_cli.commands import actions
from gitcode_cli.context import AppContext
from gitcode_cli.errors import APIError, NetworkError
from gitcode_cli.gh_proxy import ProxyError, validate_gitcode_command
from gitcode_cli.services.actions import MAX_LOG, ActionsService

SHA, OTHER = "a" * 40, "b" * 40
RUN = {
    "workflow_run_id": "111",
    "workflow_id": "1",
    "workflow_name": "build",
    "run_number": 2,
    "event": "MR",
    "head_sha": SHA,
    "status": "COMPLETED",
}
DETAIL = {**RUN, "attempt": 2, "stages": [{"inputs": "must-not-surface"}]}
JOB = {
    "id": "job-a",
    "exec_id": "execution-a",
    "name": "compile",
    "status": "FAILED",
    "steps": [
        {
            "id": "step-a",
            "job_run_id": "execution-a",
            "name": "compile",
            "status": "FAILED",
            "inputs": "must-not-surface",
        }
    ],
}
GATE = {"ci_state_passed": True, "merge_request_switch": {"only_allow_merge_if_pipeline_succeeds": True}}
PR = {"number": 42, "head": {"sha": SHA}, "can_merge_check": False, "mergeable_state": GATE}
BASE = "/api/v8/repos/o/r/actions/"
SYNTHETIC = "fixture-only-token"


def _separate_stderr_runner():
    # Click 8.0/8.1 mix streams by default; Click 8.2+ always captures them separately.
    opts = {"mix_stderr": False} if "mix_stderr" in signature(CliRunner).parameters else {}
    return CliRunner(**opts)


@pytest.fixture
def api(monkeypatch):
    expected = []
    calls = []
    v5 = MagicMock()

    def handler(req):
        assert req.url.host == "api.gitcode.com"
        assert "private-token" not in req.headers
        assert req.url.params.get("access_token") == SYNTHETIC
        assert "cookie" not in req.headers
        if req.url.path == "/api/v5/repos/o/r/pulls/42":
            assert req.method == "GET" and set(req.url.params) == {"access_token"} and not req.content
            response = v5.get()
            return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)
        method, suffix, result, query, body, http = expected.pop(0)
        calls.append((method, suffix))
        assert (req.method, req.url.path) == (method, BASE + suffix)
        assert {k: v for k, v in req.url.params.items() if k != "access_token"} == query
        assert (json.loads(req.content) if req.content else None) == body
        if isinstance(result, Exception):
            raise result
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(http, json=result)

    def expect(suffix, result, *, method="GET", query=None, body=None, http=200):
        expected.append((method, suffix, result, query or {}, body, http))

    def factory(token):
        return ActionsClient(token, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(actions, "ActionsClient", factory)
    app = AppContext(token=SYNTHETIC, repo="gitcode.com/o/r")

    def invoke(command, *args, token=SYNTHETIC, input=None, runner=None):
        test_app = app if token == SYNTHETIC else AppContext(token=token, repo=app.repo)
        result = (runner or CliRunner()).invoke(command, args, obj={"app": test_app}, input=input)
        if result.exception and not isinstance(result.exception, (SystemExit, APIError, NetworkError)):
            raise result.exception
        return result

    yield expect, invoke, v5, calls
    assert expected == []


def q(*, page="1", limit="20", **kwargs):
    return {"page": page, "per_page": limit, **kwargs}


def page(rows, total=None):
    return {"total_count": len(rows) if total is None else total, "workflow_runs": rows}


def test_list(api):
    expect, invoke, _, _ = api
    expect(
        "runs",
        page([RUN], 2),
        query=q(limit="1", workflow_id="1", branch="main", status="FAILED", event="MR", pull_request_id="42"),
    )
    result = invoke(actions.run, "list", "-L1", "-bmain", "-w1", "--pr", "42", "-eMR", "-sFAILED")
    assert result.exit_code == 0
    assert json.loads(result.output)["next_page"] == 2


def test_commit_filter_pages_after_complete_scan(api):
    expect, invoke, _, _ = api
    rows = [{**RUN, "workflow_run_id": str(i), "head_sha": OTHER if i else SHA} for i in range(100)]
    filters = {"executor": "alice", "workflow_name": "build"}
    expect("runs", page(rows, 101), query=q(limit="100", **filters))
    expect(
        "runs",
        page([{**DETAIL, "title": "deploy", "head_branch": "main"}], 101),
        query=q(page="2", limit="100", **filters),
    )
    result = invoke(
        actions.run,
        "ls",
        "-a",
        "-u",
        "alice",
        "--workflow-name",
        "build",
        "-c",
        SHA.upper(),
        "--page",
        "2",
        "-L1",
        "--json",
        "workflowDatabaseId,displayTitle,headBranch,attempt,number",
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == [
        {"workflowDatabaseId": "1", "displayTitle": "deploy", "headBranch": "main", "attempt": 2, "number": 2}
    ]


@pytest.mark.parametrize("bad", [page([RUN, RUN]), page([{**RUN, "head_sha": "abc"}]), page([RUN] * 100, 501)])
def test_commit_filter_refuses_incomplete_evidence(api, bad):
    expect, invoke, _, _ = api
    expect("runs", bad, query=q(limit="100"))
    result = invoke(actions.run, "list", "-c", SHA)
    assert isinstance(result.exception, APIError) and not result.output


@pytest.mark.parametrize(
    "args",
    [
        ("list", "-c", "abc"),
        ("list", "-u", " "),
        ("list", "-w1", "--workflow-name", "a"),
        ("list", "-q", "."),
        ("view", "111", "--json", "status", "-q", ".", "-t", "x"),
        ("rerun", "111", "--attempt", "2", "--commit", SHA, "--failed", "-j", "job-a"),
        ("rerun", "111", "--attempt", "2", "--commit", SHA, "-j", "job-a", "-j", "job-b"),
    ],
)
def test_invalid_actions_options_before_network(api, args):
    _, invoke, _, calls = api
    assert invoke(actions.run, *args).exit_code == 2 and not calls


@pytest.mark.parametrize(
    ("status", "code"), [("COMPLETED", 0), ("RUNNING", 0), ("FAILED", 1), ("CANCELED", 1), ("IGNORED", 3)]
)
def test_view_exit_uses_same_snapshot_even_if_status_not_selected(api, status, code):
    expect, invoke, _, _ = api
    expect("runs/111", {**DETAIL, "status": status})
    result = invoke(actions.run, "view", "111", "--exit-status", "--json", "databaseId,number,event")
    assert result.exit_code == code
    assert json.loads(result.output) == {"databaseId": "111", "number": 2, "event": "MR"}


def test_verbose_exit_and_basic_exit(api):
    expect, invoke, _, _ = api
    failed = {**DETAIL, "status": "FAILED", "stages": []}
    expect("runs/111", failed)
    result = invoke(actions.run, "view", "111", "-v", "--exit-status")
    assert result.exit_code == 1 and json.loads(result.output)["jobs"] == []
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", {"total_count": 0, "jobs": []})
    expect("runs/111", failed)
    assert invoke(actions.run, "view", "111", "--exit-status").exit_code == 1


def test_format_selected_fields_only(api, monkeypatch):
    expect, invoke, _, _ = api

    def jq(data, expression):
        assert data == [{"databaseId": "111"}] and expression == ".[].databaseId"
        return ["111"]

    monkeypatch.setattr(actions, "apply_jq", jq)
    expect("runs", page([RUN]), query=q())
    assert invoke(actions.run, "list", "--json", "databaseId", "-q", ".[].databaseId").output == "111\n"
    expect("workflows", {"total_count": 1, "workflows": [WORKFLOW]}, query=q())
    result = invoke(actions.workflow, "ls", "-a", "--json", "name", "-t", "{{range .}}{{.name}}{{end}}")
    assert result.output == "Build CI"
    expect("runs/111", {**DETAIL, "workflow_name": "control\x1b[0m"})
    result = invoke(actions.run, "view", "111", "--json", "workflowName", "-t", "{{.workflowName}}")
    assert isinstance(result.exception, APIError) and not result.output


@pytest.mark.parametrize("scope", [("--failed",), ("-j", "job-a")])
def test_verified_retry_translates_job_to_execution_only(api, scope):
    expect, invoke, _, _ = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", {"total_count": 2, "jobs": [JOB, {"id": "ok", "status": "COMPLETED"}]})
    expect("runs/111", DETAIL)
    expect("runs/111/retry", {"success": True}, method="POST", body={"job_run_ids": ["execution-a"]})
    result = invoke(actions.run, "rerun", "111", "--attempt", "2", "--commit", SHA, *scope)
    assert json.loads(result.output)["scope"] == ["execution-a"]


@pytest.mark.parametrize("job", [{**JOB, "status": "COMPLETED"}, {**JOB, "status": "unknown"}, {**JOB, "exec_id": ""}])
def test_failed_retry_never_falls_back_to_full_run(api, job):
    expect, invoke, _, calls = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", {"total_count": 1, "jobs": [job]})
    result = invoke(actions.run, "rerun", "111", "--attempt", "2", "--commit", SHA, "--failed")
    assert isinstance(result.exception, APIError) and all(method == "GET" for method, _ in calls)


def test_workflow_ref_short_option_requires_yaml(api):
    _, invoke, _, calls = api
    assert invoke(actions.workflow, "view", "ci.yml", "-r", "bad").exit_code == 2
    assert not calls


def test_dispatch_reads_explicit_sources(api, tmp_path):
    expect, invoke, _, _ = api
    source = tmp_path / "value"
    source.write_text("hello", encoding="utf-8")
    for args, stdin in [
        (("--json",), '{"a":"hello","b":"@-","c":"world"}'),
        (("-F", f"a=@{source}", "-f", "b=@-", "-F", "c=@-"), "world"),
    ]:
        expect(
            "workflows/1/dispatches",
            {"workflow_id": "1", "workflow_run_id": "111"},
            method="POST",
            http=201,
            body={"ref": "main", "inputs": {"a": "hello", "b": "@-", "c": "world"}},
        )
        result = invoke(actions.workflow, "run", "1", "-r", "main", *args, input=stdin)
        assert result.exit_code == 0, result.output


@pytest.mark.parametrize("stdin", ['{"x":1}', '{"x":"a","x":"b"}', "[]", "{", '{"":"x"}', "a" * 65537])
def test_invalid_dispatch_inputs_do_not_write(api, stdin):
    _, invoke, _, calls = api
    result = invoke(actions.workflow, "run", "1", "-r", "main", "--json", input=stdin)
    assert result.exit_code == 2 and not calls


def test_run_list_json_is_one_native_page_with_only_selected_fields(api):
    expect, invoke, _, calls = api
    run_id = "123456789012345678901234567890"
    name = f"build {SYNTHETIC}\x1b[0m"
    rows = [
        {**RUN, "workflow_run_id": run_id, "workflow_name": name, "conclusion": "success"},
        {"workflow_run_id": True, "workflow_name": 1, "head_sha": {}, "status": "FAILED", "event": "Push"},
    ]
    expect("runs", page(rows, 7), query=q(page="2", limit="2", branch="main", workflow_id="1"))
    result = invoke(
        actions.run,
        "list",
        "--page",
        "2",
        "-L2",
        "-bmain",
        "-w1",
        "--json",
        "status,databaseId,event,headSha,workflowName",
        runner=_separate_stderr_runner(),
    )
    assert result.exit_code == 0 and not result.stderr, result.output
    assert calls == [("GET", "runs")]
    assert SYNTHETIC not in result.stdout and "\x1b" not in result.stdout
    first, second = json.loads(result.stdout)
    assert list(first) == list(second) == ["status", "databaseId", "event", "headSha", "workflowName"]
    assert first == {
        "status": "COMPLETED",
        "databaseId": run_id,
        "event": "MR",
        "headSha": SHA,
        "workflowName": "build [REDACTED]\x1b[0m",
    }
    assert second == {
        "status": "FAILED",
        "databaseId": None,
        "event": "Push",
        "headSha": None,
        "workflowName": None,
    }


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--json", "jobs"],
        ["--json", ""],
        ["--json", "status,"],
        ["--json", "status,status"],
        ["--json", "status", "--json", "event"],
    ],
)
def test_run_list_invalid_json_is_usage_error_before_network(api, bad_args):
    _, invoke, v5, calls = api
    result = invoke(actions.run, "list", *bad_args, runner=_separate_stderr_runner())
    assert result.exit_code == 2 and not result.stdout
    assert "databaseId" in result.stderr and not calls and not v5.get.called


def test_run_list_json_empty_is_not_unavailable_or_incomplete(api):
    expect, invoke, _, calls = api
    expect("runs", page([]), query=q(page="2"))
    success = invoke(actions.run, "list", "--page", "2", "--json", "status", runner=_separate_stderr_runner())
    assert success.exit_code == 0 and success.stdout == "[]\n" and not success.stderr
    for body, code in (({}, 403), (page([], 1), 200)):
        expect("runs", body, query=q(), http=code)
        failure = invoke(actions.run, "list", "--json", "status", runner=_separate_stderr_runner())
        assert isinstance(failure.exception, APIError) and not failure.stdout
    assert calls == [("GET", "runs")] * 3


def test_run_list_json_is_discoverable_in_main_but_not_proxied(monkeypatch, tmp_config_dir):
    monkeypatch.delenv("GC_TOKEN", raising=False)
    result = CliRunner().invoke(main, ["run", "list", "--help"])
    assert result.exit_code == 0 and "--json" in result.output and "databaseId" in result.output
    with pytest.raises(ProxyError, match="refusing to fall back"):
        validate_gitcode_command(["run", "list", "--json", "databaseId"])


@pytest.mark.parametrize(
    ("group", "selector", "incompatible"),
    [(actions.run, "111", ("--json", "status")), (actions.workflow, "ci.yml", ("--yaml",))],
)
def test_actions_web_fallback_is_repository_only(api, monkeypatch, group, selector, incompatible):
    _, invoke, _, calls = api
    browser = MagicMock()
    monkeypatch.setattr(actions, "open_in_browser", browser)
    result = invoke(group, "view", selector, "-w", runner=_split_runner())
    assert result.exit_code == 0 and not result.stdout
    assert "repository Actions page" in result.stderr and "detail URL" in result.stderr
    assert invoke(group, "view", selector, "--web", *incompatible).exit_code == 2
    assert invoke(group, "view", selector, "--web", "-R", "another/repo").exit_code == 2
    browser.assert_called_once_with("https://gitcode.com/o/r/actions")
    assert not calls


def test_run_list_gh_fields_do_not_guess_conclusion_dates_or_links(api):
    expect, invoke, _, _ = api
    fields = (
        "attempt,conclusion,createdAt,databaseId,displayTitle,event,headBranch,headSha,name,number,"
        "startedAt,status,updatedAt,url,workflowDatabaseId,workflowName"
    )
    row = {**RUN, "title": "push build", "conclusion": "success", "url": "untrusted", "start_time": 1704067200}
    expect("runs", page([row]), query=q())
    result = invoke(actions.run, "list", "--json", fields)
    assert result.exit_code == 0, result.exception
    item = json.loads(result.output)[0]
    assert list(item) == fields.split(",")
    assert item["name"] == item["workflowName"] == "build"
    assert item["displayTitle"] == "push build" and item["startedAt"] == "2024-01-01T00:00:00Z"
    assert item["status"] == "COMPLETED"
    assert all(item[k] is None for k in ("conclusion", "createdAt", "updatedAt", "url", "attempt", "headBranch"))
    expect("runs", page([RUN]), query=q())
    assert json.loads(invoke(actions.run, "list", "--json", "name,status").output) == [
        {"name": "build", "status": "COMPLETED"}
    ]
    help_text = invoke(actions.run, "list", "--help").output
    assert "are null" in help_text and all(key in help_text for key in fields.split(","))


def test_view_run_jobs_and_step_window(api):
    expect, invoke, _, _ = api
    for suffix, data in (("jobs", {"total_count": 2, "jobs": [JOB, {**JOB, "id": "job-b"}]}), ("jobs/job-a", JOB)):
        expect("runs/111", DETAIL)
        expect(f"runs/111/{suffix}", data)
        expect("runs/111", DETAIL)
    jobs = invoke(actions.run, "view", "111", "-a2", "--commit", SHA, "--limit", "1")
    assert json.loads(jobs.output)["next_offset"] == 1
    assert json.loads(jobs.output)["jobs"] == [{"id": "job-a", "name": "compile", "status": "FAILED"}]
    result = invoke(actions.run, "view", "111", "--job", "job-a")
    assert result.exit_code == 0 and "must-not-surface" not in result.output
    assert json.loads(result.output)["steps"][0]["job_run_id"] == "execution-a"


def _stage(stage_id, jobs):
    return {"id": stage_id, "name": "pipeline", "status": "RUNNING", "jobs": jobs, "pre": ["never-export"]}


def test_view_with_steps_one_detail_only_no_raw_or_inferred_fields(api):
    expect, invoke, _, calls = api
    step_name = "编译 🧪 " + SYNTHETIC
    job = {**JOB, "steps": [{**JOB["steps"][0], "name": step_name, "env": ["never-export"]}], "message": "never-export"}
    job2 = {**job, "id": "job-b", "status": "COMPLETED", "steps": []}
    third = {**job, "id": "job-c", "status": "NATIVE_UNKNOWN"}
    stages = [_stage("stage-z", [job]), _stage("stage-a", [job2, third])]
    for _ in range(2):
        expect("runs/111", {**DETAIL, "stages": stages, "title": "never-export"})
    args = ("view", "111", "--with-steps", "--commit", SHA.upper(), "--attempt", "2", "--limit", "2")
    result = invoke(actions.run, *args)
    assert result.exit_code == 0
    assert not any(s in result.output for s in ("never-export", "must-not-surface", SYNTHETIC, "\x1b", "conclusion"))
    assert json.loads(result.output) == {
        "run": {"workflow_run_id": "111", "attempt": 2, "head_sha": SHA},
        "jobs": [
            {
                "id": "job-a",
                "name": "compile",
                "status": "FAILED",
                "stage": {"id": "stage-z", "name": "pipeline", "status": "RUNNING"},
                "steps": [{"id": "step-a", "name": "编译 🧪 [REDACTED]", "status": "FAILED"}],
            },
            {
                "id": "job-b",
                "name": "compile",
                "status": "COMPLETED",
                "stage": {"id": "stage-a", "name": "pipeline", "status": "RUNNING"},
                "steps": [],
            },
        ],
        "total_count": 3,
        "next_offset": 2,
    }
    second = json.loads(invoke(actions.run, *args, "--offset", "2").output)
    assert second["next_offset"] is None and second["total_count"] == 3
    assert [job["status"] for job in second["jobs"]] == ["NATIVE_UNKNOWN"]
    assert calls == [("GET", "runs/111")] * 2


@pytest.mark.parametrize("stages", [[], [_stage("stage-a", [])]])
def test_view_with_steps_valid_empty_hierarchy(api, stages):
    expect, invoke, _, _ = api
    expect("runs/111", {**DETAIL, "stages": stages})
    data = json.loads(invoke(actions.run, "view", "111", "--with-steps").output)
    assert data["total_count"] == 0 and data["jobs"] == [] and data["next_offset"] is None


@pytest.mark.parametrize(
    "patch",
    [
        {"workflow_run_id": "wrong"},
        {"attempt": True},
        {"attempt": 3},
        {"head_sha": OTHER},
        {"head_sha": SHA[:7]},
        {"stages": None},
        {"stages": [None]},
        {"stages": [{"jobs": {}}]},
        {"stages": [_stage("s", [None])]},
        {"stages": [_stage("s", [{"id": "j"}])]},
        {"stages": [_stage("s", [{**JOB, "steps": [1]}])]},
        {"stages": [_stage("s", [{**JOB, "status": {"log": "never-export"}}])]},
        {"stages": [_stage("s", [{**JOB, "steps": [{"name": "no id", "status": "RUNNING"}]}])]},
        {"stages": [_stage("s", [{**JOB, "name": "X" * 513}])]},
    ],
)
def test_view_with_steps_refuses_invalid_hierarchy_or_identity_without_output(api, patch):
    expect, invoke, _, calls = api
    expect("runs/111", {**DETAIL, **patch})
    result = invoke(actions.run, "view", "111", "--with-steps", "--attempt", "2", "--commit", SHA)
    assert result.exit_code != 0 and isinstance(result.exception, APIError) and result.stdout == ""
    assert calls == [("GET", "runs/111")]


@pytest.mark.parametrize(
    "args",
    [
        ["--job", "j"],
        ["--log"],
        ["--step", "s"],
        ["--sort", "desc"],
        ["--sort", "asc"],
        ["--limit", "101"],
        ["--commit", "a" * 39],
        ["--commit", "z" * 40],
    ],
)
def test_view_with_steps_conflicts_before_network(api, args):
    _, invoke, _, calls = api
    assert invoke(actions.run, "view", "111", "--with-steps", *args).exit_code == 2
    assert not calls


def test_view_with_steps_budget_counts_steps_across_selected_jobs(api):
    expect, invoke, _, _ = api
    long_job = {**JOB, "steps": [{**JOB["steps"][0], "id": f"step-{i}"} for i in range(100)]}
    data = {**DETAIL, "stages": [_stage("s", [long_job, {**JOB, "id": "job-b"}])]}
    expect("runs/111", data)
    rejected = invoke(actions.run, "view", "111", "--with-steps")
    assert isinstance(rejected.exception, APIError) and "100 steps" in str(rejected.exception)
    assert not rejected.output
    expect("runs/111", data)
    limited = json.loads(invoke(actions.run, "view", "111", "--with-steps", "--limit", "1").output)
    assert len(limited["jobs"][0]["steps"]) == 100 and limited["next_offset"] == 1


@pytest.mark.parametrize(
    ("stages", "diagnostic"),
    [
        ([_stage("s", [JOB]), _stage("s", [])], "Duplicate Actions snapshot stage ID"),
        ([_stage("s1", [JOB]), _stage("s2", [JOB])], "Duplicate Actions snapshot job ID"),
        (
            [_stage("s", [JOB, {**JOB, "id": "offline", "steps": JOB["steps"] * 2}])],
            "Duplicate Actions snapshot step ID",
        ),
        ([_stage("s", [{**JOB, "steps": JOB["steps"] * 2}])], "Duplicate Actions snapshot step ID"),
        ([_stage("s", [JOB, {**JOB, "id": "bad/id"}])], "Invalid Actions resource identifier"),
        ([_stage("s", [JOB, {**JOB, "id": "off-page", "steps": None}])], "Invalid Actions collection: steps"),
        ([_stage("s", [JOB]), _stage("ambiguous%2F", [])], "Invalid Actions resource identifier"),
    ],
)
def test_view_with_steps_validates_full_hierarchy_before_emitting_window(api, stages, diagnostic):
    expect, invoke, _, calls = api
    expect("runs/111", {**DETAIL, "stages": stages})
    result = invoke(
        main,
        "--token",
        SYNTHETIC,
        "-R",
        "o/r",
        "run",
        "view",
        "111",
        "--with-steps",
        "--limit",
        "1",
        runner=_separate_stderr_runner(),
    )
    assert result.exit_code == 1 and diagnostic in result.stderr and result.stdout == ""
    assert calls == [("GET", "runs/111")]


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("id", "\ud800"),
        ("id", "unsafe\u009b"),
        ("name", "bad \udc00"),
        ("name", "compile\x1b[31m"),
        ("name", "a\u202e"),
        ("status", "RUNNING\ud800"),
        ("status", "FAILED\nCOMPLETED"),
    ],
)
def test_view_with_steps_rejects_non_scalar_or_control_text(api, field, text):
    expect, invoke, _, _ = api
    job = {**JOB, "steps": [{**JOB["steps"][0], field: text}]}
    # JSON escape sequences for lone surrogates can arrive over valid ASCII transport.
    expect(
        "runs/111", httpx.Response(200, content=json.dumps({**DETAIL, "stages": [_stage("s", [job])]}).encode("ascii"))
    )
    result = invoke(actions.run, "view", "111", "--with-steps")
    assert isinstance(result.exception, APIError) and result.stdout == ""


@pytest.mark.parametrize(("field", "text"), [("id", SYNTHETIC), ("id", "access_token=hidden"), ("status", SYNTHETIC)])
def test_view_with_steps_never_rewrites_identity_or_status_to_redaction_placeholder(api, field, text):
    expect, invoke, _, _ = api
    expect("runs/111", {**DETAIL, "stages": [_stage("s", [{**JOB, field: text}])]})
    result = invoke(
        main,
        "--token",
        SYNTHETIC,
        "-R",
        "o/r",
        "run",
        "view",
        "111",
        "--with-steps",
        runner=_separate_stderr_runner(),
    )
    assert result.exit_code == 1 and result.stdout == ""
    assert "Cannot safely display Actions snapshot identity or status" in result.stderr
    assert text not in result.stderr


@pytest.mark.parametrize(
    ("order", "offset", "start", "end", "next_offset"), [("asc", 0, 0, 3, 3), ("desc", 10, 5, 10, 5)]
)
def test_step_log(api, order, offset, start, end, next_offset):
    expect, invoke, _, _ = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs/job-a", JOB)
    expect(
        "runs/111/jobs/job-a/logs",
        {"log": "\x1b[31m error: " + SYNTHETIC, "start_offset": start, "end_offset": end, "has_more": True},
        method="POST",
        body={"step_id": "step-a", "offset": offset, "limit": 7, "sort": order},
    )
    expect("runs/111", DETAIL)
    ret = invoke(
        actions.run,
        "view",
        "111",
        "--job",
        "job-a",
        "--log",
        "--step",
        "step-a",
        "--limit",
        "7",
        "--offset",
        str(offset),
        "--sort",
        order,
    )
    assert ret.exit_code == 0 and SYNTHETIC not in ret.output and "\x1b" not in ret.output
    assert json.loads(ret.output)["next_offset"] == next_offset


def test_attempt_race_discards_logs(api):
    expect, invoke, _, _ = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs/job-a", JOB)
    expect(
        "runs/111/jobs/job-a/logs",
        {"log": "incorrect-run-log", "start_offset": 0, "end_offset": 1, "has_more": False},
        method="POST",
        body={"step_id": "step-a", "offset": 0, "limit": 20, "sort": "asc"},
    )
    expect("runs/111", {**DETAIL, "attempt": 3})
    ret = invoke(actions.run, "view", "111", "-jjob-a", "--log", "--step", "step-a")
    assert isinstance(ret.exception, APIError) and "incorrect-run-log" not in ret.output


@pytest.mark.parametrize(
    "args",
    [
        ("view", "111", "--log"),
        ("view", "111", "--step", "x"),
        ("view", "111", "--sort", "desc"),
        ("list", "--limit", "101"),
        ("rerun", "111"),
    ],
)
def test_invalid_usage_without_http(api, args):
    _, invoke, _, calls = api
    assert invoke(actions.run, *args).exit_code == 2 and not calls


def test_workflows(api):
    expect, invoke, _, _ = api
    expect("workflows", {"total_count": 0, "workflows": []}, query=q(page="2"))
    assert json.loads(invoke(actions.workflow, "list", "--page", "2").output)["workflows"] == []
    expect(
        "workflows/ci.yml/dispatches",
        {"workflow_run_id": "111", "workflow_id": "1"},
        method="POST",
        http=201,
        body={"inputs": {"value": "a=b"}, "ref": "features/two"},
    )
    ret = invoke(actions.workflow, "run", "ci.yml", "--ref", "features/two", "-f", "value=a=b")
    assert json.loads(ret.output)["workflow_run_id"] == "111"
    assert invoke(actions.workflow, "run", "ci.yml", "-r", "main", "-f", "k=a", "-f", "k=b").exit_code == 2


@pytest.mark.parametrize(
    ("extra", "suffix", "body"),
    [([], "rerun", None), (["--job-run-id", "execution-a"], "retry", {"job_run_ids": ["execution-a"]})],
)
def test_rerun_scope(api, extra, suffix, body):
    expect, invoke, _, _ = api
    expect("runs/111", DETAIL)
    if extra:
        expect("runs/111/jobs", {"total_count": 1, "jobs": [JOB]})
        expect("runs/111", DETAIL)
    expect(f"runs/111/{suffix}", {"success": True}, method="POST", body=body)
    res = invoke(actions.run, "rerun", "111", "--commit", SHA, "--attempt", "2", *extra)
    assert json.loads(res.output)["scope"] == (["execution-a"] if extra else "entire_run")


def test_retry_unknown_execution_id_no_write(api):
    expect, invoke, _, calls = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", {"total_count": 1, "jobs": [JOB]})
    res = invoke(actions.run, "rerun", "111", "--commit", SHA, "--attempt", "2", "--job-run-id", "job-a")
    assert isinstance(res.exception, APIError) and all(v[0] == "GET" for v in calls)


def checkq(size="25", page="1"):
    return q(page=page, limit=size, event="MR", pull_request_id="42")


@pytest.mark.parametrize(
    ("run_status", "exit_code", "outcome"),
    [
        ("COMPLETED", 0, "observed_completed"),
        ("RUNNING", 8, "pending"),
        ("FAILED", 1, "failed_or_canceled"),
        ("IGNORED", 3, "unknown_status"),
    ],
)
def test_checks_gates_and_observed_attempt_are_independent(api, run_status, exit_code, outcome):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    old = {**RUN, "workflow_run_id": "444", "run_number": 1, "head_sha": OTHER}
    expect("runs", page([RUN, old]), query=checkq())
    expect("runs/111", {**DETAIL, "status": run_status})
    if run_status == "COMPLETED":
        expect("runs", page([RUN, old]), query=checkq())
        expect("runs/111", DETAIL)
    ret = invoke(actions.pr_checks, "42")
    assert ret.exit_code == exit_code
    report = json.loads(ret.output)
    assert report["reported_gates"]["can_merge_check"] is False and report["outcome"] == outcome
    assert report["observed_actions"]["runs"][0]["run"]["attempt"] == 2
    assert v5.get.call_count == 2


@pytest.mark.parametrize(
    ("rows", "total", "outcome"),
    [
        ([{**RUN, "head_sha": OTHER}], 1, "unknown_revision"),
        ([], 0, "no_observed_runs"),
        ([{**RUN, "head_sha": OTHER}], 2, "incomplete_scan"),
        ([{**RUN, "workflow_run_id": ""}], 1, "unknown"),
        ([{**RUN, "event": "Push"}], 1, "unknown"),
    ],
)
def test_checks_unknown_is_not_success(api, rows, total, outcome):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    expect("runs", page(rows, total), query=checkq("1"))
    ret = invoke(actions.pr_checks, "42", "--scan-limit", "1")
    assert ret.exit_code == 3 and json.loads(ret.output)["outcome"] == outcome


def test_checks_next_page_latest_and_head_change(api):
    expect, invoke, v5, _ = api
    v5.get.side_effect = [PR, {**PR, "head": {"sha": OTHER}}]
    rows = [{**RUN, "run_number": n, "workflow_run_id": str(n)} for n in range(25)]
    expect("runs", page(rows, 26), query=checkq())
    expect("runs", page([{**RUN, "run_number": 25}], 26), query=checkq(page="2"))
    expect("runs/111", {**DETAIL, "run_number": 25})
    expect("runs", page(rows, 26), query=checkq())
    expect("runs", page([{**RUN, "run_number": 25}], 26), query=checkq(page="2"))
    expect("runs/111", {**DETAIL, "run_number": 25})
    result = invoke(actions.pr_checks, "42")
    assert result.exit_code == 3
    assert json.loads(result.output)["outcome"] == "head_changed"
    assert json.loads(result.output)["observed_actions"]["observed_for_sha"] == SHA


def test_checks_unavailable(api):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    expect("runs", {}, http=403, query=checkq())
    report = json.loads(invoke(actions.pr_checks, "42").output)
    assert report["outcome"] == "actions_unavailable" and report["reported_gates"]["ci_state_passed"]


def test_checks_no_head(api):
    _, invoke, v5, _ = api
    v5.get.return_value = {**PR, "head": {"sha": "abc"}}
    assert json.loads(invoke(actions.pr_checks, "42").output)["outcome"] == "unknown_head"


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (httpx.ConnectError("sensitive text"), NetworkError),
        (httpx.Response(200, text="not json"), APIError),
        (httpx.Response(200, json=[]), APIError),
        (httpx.Response(200, content=b"a" * (MAX_RESPONSE + 1)), APIError),
        (httpx.Response(302, headers={"Location": "https://never.invalid/"}), APIError),
    ],
)
def test_bound_and_no_follow_or_secret_echo(api, exc, kind):
    expect, invoke, _, calls = api
    expect("runs", exc, query=q())
    result = invoke(actions.run, "list")
    assert isinstance(result.exception, kind) and len(calls) == 1
    assert SYNTHETIC not in str(result.exception) and "sensitive text" not in str(result.exception)


@pytest.mark.parametrize("http", [202, 403, 502])
def test_no_automatic_write_retry(api, http):
    expect, invoke, _, calls = api
    expect("workflows/ci.yml/dispatches", {}, method="POST", http=http, body={"ref": "main", "inputs": {}})
    result = invoke(actions.workflow, "run", "ci.yml", "-r", "main")
    assert "Verify remote runs" in str(result.exception) and len(calls) == 1


@pytest.mark.parametrize("value", [".", "..", "../other", "a%2fb", "/a", "https://example.com", "a#b", ""])
def test_bad_path_no_request(api, value):
    _, invoke, _, calls = api
    assert isinstance(invoke(actions.run, "view", value).exception, APIError) and not calls


def test_log_shape_size_and_cursor_contract():
    svc = ActionsService(MagicMock(), "o", "r")
    for bad in [{"log": 4}, {"log": "x" * (MAX_LOG + 1)}, {"has_more": True}, {"end_offset": -1}]:
        svc.client.call.return_value = {"log": "", "start_offset": 0, "end_offset": 0, "has_more": False, **bad}
        with pytest.raises(APIError):
            svc.logs("111", JOB, "step-a", 0, 1, "asc")
    with pytest.raises(APIError, match="not present"):
        svc.logs("111", JOB, "other", 0, 1, "asc")


@pytest.mark.parametrize(
    ("listed", "latest", "detail_expected"),
    [
        ([RUN], {**DETAIL, "attempt": 3, "status": "RUNNING"}, True),
        ([{**RUN, "workflow_run_id": "other", "run_number": 3}], DETAIL, False),
    ],
)
def test_checks_same_head_cannot_green_after_run_or_attempt_changes(api, listed, latest, detail_expected):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    expect("runs", page([RUN]), query=checkq())
    expect("runs/111", DETAIL)
    expect("runs", page(listed), query=checkq())
    if detail_expected:
        expect("runs/111", latest)
    result = invoke(actions.pr_checks, "42")
    assert result.exit_code == 3
    report = json.loads(result.output)
    assert report["outcome"] == "actions_changed"
    assert report["observed_actions"]["outcome"] == "observed_completed"
    assert v5.get.call_count == 2


@pytest.mark.parametrize(
    ("gate", "exit_code", "outcome"),
    [
        ({**GATE, "ci_state_passed": False}, 1, "ci_gate_not_passed"),
        ({"ci_state_passed": True}, 3, "ci_gate_unverified"),
        (
            {"ci_state_passed": True, "merge_request_switch": {"only_allow_merge_if_pipeline_succeeds": False}},
            3,
            "ci_gate_unverified",
        ),
    ],
)
def test_completed_runs_do_not_override_unpassed_or_disabled_gate(api, gate, exit_code, outcome):
    expect, invoke, v5, _ = api
    # A same-head configuration/gate change between snapshots is enough to prevent exit 0.
    v5.get.side_effect = [PR, {**PR, "mergeable_state": gate}]
    for _ in range(2):
        expect("runs", page([RUN]), query=checkq())
        expect("runs/111", DETAIL)
    result = invoke(actions.pr_checks, "42")
    assert result.exit_code == exit_code
    report = json.loads(result.output)
    assert report["outcome"] == outcome
    assert report["observed_actions"]["stable_on_reread"]


def test_v5_snapshot_error_keeps_response_body_and_location_out_of_diagnostics(api):
    _, invoke, v5, calls = api
    v5.get.return_value = httpx.Response(
        403, json={"message": "private-body"}, headers={"Location": "https://untrusted.invalid/"}
    )
    result = invoke(actions.pr_checks, "42")
    assert isinstance(result.exception, APIError) and result.exception.status_code == 403
    assert "private-body" not in str(result.exception) and "untrusted.invalid" not in str(result.exception)
    assert "private-body" not in result.output and not calls


@pytest.mark.parametrize("scope", [[], ["--job-run-id", "execution-a"]])
def test_write_requires_auth_before_any_request(api, scope):
    _, invoke, _, calls = api
    result = invoke(actions.run, "rerun", "111", "--commit", SHA, "--attempt", "2", *scope, token="")
    assert "Authenticate with gc" in str(result.exception)
    result = invoke(actions.workflow, "run", "ci.yml", "--ref", "main", token="")
    assert "Authenticate with gc" in str(result.exception) and not calls


@pytest.mark.parametrize(
    "job_payload",
    [
        {"total_count": 2, "jobs": [JOB]},
        {"total_count": 1, "jobs": [{**JOB, "exec_id": "other"}]},
        {"total_count": 1, "jobs": [{**JOB, "steps": []}]},
        {"total_count": 1, "jobs": [{**JOB, "steps": [{"job_run_id": "other"}]}]},
        {"total_count": 2, "jobs": [JOB, {**JOB, "id": "other-job", "status": "COMPLETED"}]},
    ],
)
def test_retry_unverified_execution_identity_never_writes(api, job_payload):
    expect, invoke, _, calls = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", job_payload)
    res = invoke(actions.run, "rerun", "111", "--commit", SHA, "--attempt", "2", "--job-run-id", "execution-a")
    assert isinstance(res.exception, APIError) and len(calls) == 2 and all(v[0] == "GET" for v in calls)


def test_retry_discards_job_identity_if_attempt_changed(api):
    expect, invoke, _, calls = api
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", {"total_count": 1, "jobs": [JOB]})
    expect("runs/111", {**DETAIL, "attempt": 3})
    res = invoke(actions.run, "rerun", "111", "--commit", SHA, "--attempt", "2", "--job-run-id", "execution-a")
    assert "requested commit/attempt" in str(res.exception) and all(v[0] == "GET" for v in calls)


def test_dispatch_exact_identity_mismatch_is_uncertain_without_retry(api):
    expect, invoke, _, calls = api
    expect(
        "workflows/1/dispatches",
        {"workflow_run_id": "111", "workflow_id": "2"},
        method="POST",
        http=201,
        body={"ref": "main", "inputs": {}},
    )
    result = invoke(actions.workflow, "run", "1", "--ref", "main")
    assert "Unconfirmed workflow dispatch" in str(result.exception)
    assert "Verify remote runs" in str(result.exception) and len(calls) == 1


def test_dispatch_active_token_is_never_sent_as_workflow_input(api):
    _, invoke, _, calls = api
    result = invoke(actions.workflow, "run", "ci.yml", "--ref", "main", "-f", f"value={SYNTHETIC}")
    assert "Refusing to include" in str(result.exception) and SYNTHETIC not in str(result.exception) and not calls


def test_transport_ignores_environment_and_clears_cookies(monkeypatch, api):
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.invalid:8888")
    client = ActionsClient(SYNTHETIC)
    try:
        assert not client._http.trust_env and not client._http.follow_redirects
    finally:
        client.close()
    expect, invoke, v5, _ = api
    v5.get.return_value = httpx.Response(200, json=PR, headers={"Set-Cookie": "session=test; Path=/"})
    expect("runs", page([]), query=checkq())
    assert invoke(actions.pr_checks, "42").exit_code == 3


CANCEL = ("cancel", "111", "--attempt", "2", "--commit", SHA)
RUNNING = {**DETAIL, "status": "RUNNING"}


@pytest.mark.parametrize(("answer", "opt"), [("y\n", ()), (None, ("--yes",))])
def test_cancel_stops_only_matching_attempt_once(api, answer, opt):
    expect, invoke, _, calls = api
    expect("runs/111", RUNNING)
    expect("runs/111/stop", {"success": True}, method="POST")
    expect("runs/111", {**RUNNING, "status": "CANCELED"})
    result = invoke(actions.run, *CANCEL, *opt, input=answer, runner=_separate_stderr_runner())
    assert result.exit_code == 0, result.output
    stdout = result.stdout
    if answer is not None:
        assert "Stop " in result.stderr
        # Older Click's simulated readline echoes the single typed answer to stdout.
        stdout = stdout.removeprefix(f" {answer}").removeprefix(answer)
    assert json.loads(stdout)["result"] == "canceled"
    assert calls == [("GET", "runs/111"), ("POST", "runs/111/stop"), ("GET", "runs/111")]


def test_cancel_declined_and_missing_auth_or_invalid_sha_are_no_requests(api):
    _, invoke, _, calls = api
    declined = invoke(actions.run, *CANCEL, input="n\n")
    assert declined.exit_code == 1 and "Aborted" in declined.output
    assert "--commit requires a full" in invoke(actions.run, *CANCEL[:-1], "abc", "--yes").output
    assert "Authenticate with gc" in str(invoke(actions.run, *CANCEL, "--yes", token="").exception)
    assert not calls


@pytest.mark.parametrize(
    ("detail", "error"),
    [
        ({**RUNNING, "workflow_run_id": "other"}, "run ID"),
        ({**RUNNING, "head_sha": OTHER}, "commit/attempt"),
        ({**RUNNING, "attempt": 3}, "commit/attempt"),
        ({**RUNNING, "status": "PAUSED"}, "RUNNING"),
        ({**RUNNING, "status": "COMPLETED"}, "RUNNING"),
        ({**RUNNING, "status": "UNRECOGNIZED"}, "RUNNING"),
    ],
)
def test_cancel_stale_or_not_running_does_not_write(api, detail, error):
    expect, invoke, _, calls = api
    expect("runs/111", detail)
    result = invoke(actions.run, *CANCEL, "--yes")
    assert isinstance(result.exception, APIError) and error in str(result.exception)
    assert calls == [("GET", "runs/111")]


def test_cancel_is_idempotent_when_same_attempt_already_canceled(api):
    expect, invoke, _, calls = api
    expect("runs/111", {**RUNNING, "status": "CANCELED"})
    result = invoke(actions.run, *CANCEL, "--yes")
    assert result.exit_code == 0 and json.loads(result.stdout)["result"] == "already_canceled"
    assert calls == [("GET", "runs/111")]


@pytest.mark.parametrize("status", ["RUNNING", "COMPLETED", "UNRECOGNIZED"])
def test_cancel_acceptance_without_canceled_status_is_nonzero(api, status):
    expect, invoke, _, calls = api
    expect("runs/111", RUNNING)
    expect("runs/111/stop", {"success": True}, method="POST")
    expect("runs/111", {**RUNNING, "status": status})
    result = invoke(actions.run, *CANCEL, "--yes")
    assert result.exit_code == 3
    assert json.loads(result.stdout)["result"] == "requested_not_confirmed"
    assert calls.count(("POST", "runs/111/stop")) == 1


@pytest.mark.parametrize(
    "readback",
    [
        {**RUNNING, "status": "CANCELED", "attempt": 3},
        {**RUNNING, "status": "CANCELED", "head_sha": OTHER},
        httpx.Response(404, json={"message": "detail missing"}),
        httpx.ReadTimeout("read-back timed out"),
    ],
)
def test_cancel_does_not_attribute_an_unverified_readback(api, readback):
    expect, invoke, _, calls = api
    expect("runs/111", RUNNING)
    expect("runs/111/stop", {"success": True}, method="POST")
    expect("runs/111", readback)
    result = invoke(actions.run, *CANCEL, "--yes")
    assert "Stop requested, but read-back could not verify" in str(result.exception)
    assert result.stdout == "" and calls.count(("POST", "runs/111/stop")) == 1


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        ({"success": False}, 200),
        ({"success": "true"}, 200),
        ({"success": True}, 202),
        ({"message": "bad"}, 403),
        (httpx.ReadTimeout("maybe acted"), 200),
    ],
)
def test_cancel_rejected_or_uncertain_stop_never_retries(api, reply, status):
    expect, invoke, _, calls = api
    expect("runs/111", RUNNING)
    expect("runs/111/stop", reply, method="POST", http=status)
    result = invoke(actions.run, *CANCEL, "--yes")
    assert "Verify remote runs" in str(result.exception)
    assert result.stdout == "" and calls == [("GET", "runs/111"), ("POST", "runs/111/stop")]


WORKFLOW = {"workflow_id": "123", "file_path": ".gitcode/workflows/ci.yml", "name": "Build CI", "state": "active"}


@pytest.mark.parametrize("selector", ["123", "ci.yml", ".gitcode/workflows/ci.yml", "Build CI"])
def test_workflow_view_uses_exact_read_only_listing_projection(api, selector):
    expect, invoke, _, calls = api
    expect("workflows", {"total_count": 1, "workflows": [{**WORKFLOW, "yaml": "private"}]}, query=q(limit="100"))
    result = invoke(actions.workflow, "view", selector)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == WORKFLOW
    assert calls == [("GET", "workflows")]


@pytest.mark.parametrize(
    ("changed", "repeat", "error"),
    [
        (False, False, None),
        (True, False, "listing changed"),
        (False, True, "repeated workflow ID"),
    ],
)
def test_workflow_view_paginates_for_unique_definition(api, changed, repeat, error):
    expect, invoke, _, calls = api
    rows = [
        {"workflow_id": str(i), "file_path": f"ci/{i}.yml", "name": f"CI {i}", "state": "disabled"} for i in range(100)
    ]
    expect("workflows", {"total_count": 101, "workflows": rows}, query=q(limit="100"))
    if changed:
        expect("workflows", {"total_count": 102, "workflows": [WORKFLOW, rows[0]]}, query=q(limit="100", page="2"))
    else:
        expect(
            "workflows",
            {"total_count": 101, "workflows": [rows[0] if repeat else WORKFLOW]},
            query=q(limit="100", page="2"),
        )
    result = invoke(actions.workflow, "view", "ci.yml", "--scan-limit", "200")
    if error is None:
        assert json.loads(result.stdout) == WORKFLOW
    else:
        assert error in str(result.exception)
    assert calls == [("GET", "workflows"), ("GET", "workflows")]


@pytest.mark.parametrize(
    ("rows", "count", "selector", "error"),
    [
        ([WORKFLOW], 2, "123", "incomplete"),
        ([WORKFLOW, {**WORKFLOW, "workflow_id": "2"}], 2, "ci.yml", "Ambiguous"),
        ([WORKFLOW], 1, "ci", "No matching"),
        ([{"workflow_id": "123"}], 1, "123", "Incomplete workflow metadata"),
    ],
)
def test_workflow_view_fails_closed_on_incomplete_or_ambiguous_listing(api, rows, count, selector, error):
    expect, invoke, _, calls = api
    limit = 1 if count > len(rows) else len(rows)
    expect("workflows", {"total_count": count, "workflows": rows}, query=q(limit=str(limit)))
    result = invoke(actions.workflow, "view", selector, "--scan-limit", str(limit))
    assert error in str(result.exception) and result.stdout == ""
    assert calls == [("GET", "workflows")]


def test_workflow_view_validates_selector_and_scan_limit_before_network(api):
    _, invoke, _, calls = api
    assert isinstance(invoke(actions.workflow, "view", "\x1b[1r").exception, APIError)
    assert invoke(actions.workflow, "view", "ci.yml", "--scan-limit", "501").exit_code == 2
    assert not calls


def test_workflow_view_prefers_exact_id_to_colliding_workflow_name(api):
    expect, invoke, _, _ = api
    other = {**WORKFLOW, "workflow_id": "999", "name": "123"}
    expect("workflows", {"total_count": 2, "workflows": [other, WORKFLOW]}, query=q(limit="100"))
    result = invoke(actions.workflow, "view", "123")
    assert json.loads(result.stdout) == WORKFLOW


@pytest.mark.parametrize("phase", ["before", "stop", "after"])
def test_cancel_rejects_duplicate_keys_in_identity_and_acknowledgment(api, phase):
    expect, invoke, _, calls = api
    before = (
        httpx.Response(200, content=(json.dumps(RUNNING)[:-1] + ', "attempt": 99, "attempt": 2}').encode())
        if phase == "before"
        else RUNNING
    )
    expect("runs/111", before)
    expected_calls = [("GET", "runs/111")]
    if phase != "before":
        stop = (
            httpx.Response(200, content=b'{"success":false,"success":true}') if phase == "stop" else {"success": True}
        )
        expect("runs/111/stop", stop, method="POST")
        expected_calls.append(("POST", "runs/111/stop"))
    if phase == "after":
        body = json.dumps(RUNNING)[:-1] + ', "status": "CANCELED"}'
        expect("runs/111", httpx.Response(200, content=body.encode()))
        expected_calls.append(("GET", "runs/111"))
    result = invoke(actions.run, *CANCEL, "--yes")
    assert isinstance(result.exception, APIError) and result.stdout == ""
    assert ("Verify remote runs" in str(result.exception)) == (phase != "before")
    assert calls == expected_calls


def _split_runner():
    return CliRunner(**({"mix_stderr": False} if "mix_stderr" in signature(CliRunner).parameters else {}))


@pytest.mark.parametrize(
    ("status", "exit_code"),
    [("COMPLETED", 0), ("FAILED", 1), ("CANCELED", 1), ("RUNNING", 8), ("IGNORED", 3)],
)
def test_check_rows_keep_native_state_and_exit(api, status, exit_code):
    expect, invoke, v5, calls = api
    v5.get.return_value = PR
    name = "build " + SYNTHETIC + "\x1b[0m"
    for _ in range(2 if status == "COMPLETED" else 1):
        expect("runs", page([RUN]), query=checkq())
        expect("runs/111", {**DETAIL, "status": status, "workflow_name": name})
    result = invoke(actions.pr_checks, "42", "--json", "event,state,workflow", runner=_split_runner())
    assert result.exit_code == exit_code
    assert v5.get.call_count == 2 and all(method == "GET" for method, _ in calls)
    assert SYNTHETIC not in result.output and "\x1b" not in result.output
    assert list(json.loads(result.stdout)[0]) == ["event", "state", "workflow"]
    assert json.loads(result.stdout) == [{"workflow": "build [REDACTED]\x1b[0m", "state": status, "event": "MR"}]


@pytest.mark.parametrize(
    ("gate", "outcome", "code"),
    [
        ({**GATE, "ci_state_passed": False}, "ci_gate_not_passed", 1),
        ({"ci_state_passed": True}, "ci_gate_unverified", 3),
    ],
)
def test_projected_completed_runs_never_erase_v5_gate_failure(api, gate, outcome, code):
    expect, invoke, v5, _ = api
    v5.get.side_effect = [PR, {**PR, "mergeable_state": gate}]
    for _ in range(2):
        expect("runs", page([RUN]), query=checkq())
        expect("runs/111", {**DETAIL, "workflow_name": 0})
    result = invoke(actions.pr_checks, "42", "--json", "workflow,state", runner=_split_runner())
    assert result.exit_code == code and outcome in result.stderr
    assert json.loads(result.stdout) == [{"workflow": None, "state": "COMPLETED"}]


@pytest.mark.parametrize(
    ("mode", "outcome"),
    [
        ("empty", "no_observed_runs"),
        ("denied", "actions_unavailable"),
        ("different", "unknown_revision"),
        ("partial", "incomplete_scan"),
        ("head", "head_changed"),
        ("attempt", "actions_changed"),
    ],
)
def test_projected_no_rows_distinguishes_empty_from_unknown(api, mode, outcome):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    if mode in {"head", "attempt"}:
        for index in range(2):
            expect("runs", page([RUN]), query=checkq("1"))
            expect("runs/111", {**DETAIL, "attempt": 2 + int(index == 1 and mode == "attempt")})
        if mode == "head":
            v5.get.side_effect = [PR, {**PR, "head": {"sha": OTHER}}]
    elif mode == "denied":
        expect("runs", {}, http=403, query=checkq("1"))
    elif mode == "empty":
        expect("runs", page([]), query=checkq("1"))
    else:
        expect("runs", page([{**RUN, "head_sha": OTHER}], 2 if mode == "partial" else 1), query=checkq("1"))
    result = invoke(actions.pr_checks, "42", "--scan-limit", "1", "--json", "state", runner=_split_runner())
    assert result.exit_code == 3 and outcome in result.stderr
    assert result.stdout == ("[]\n" if mode == "empty" else "")


@pytest.mark.parametrize(
    "args",
    [
        ["--json", "unknownField"],
        ["--json", ""],
        ["--json", "state,"],
        ["--json", "state,state"],
        ["--json", "state", "--json", "event"],
        ["--json", "state", "-R", "elsewhere/repo"],
    ],
)
def test_invalid_check_projection_never_reads(api, args):
    _, invoke, v5, calls = api
    assert invoke(actions.pr_checks, "42", *args).exit_code == 2
    assert not calls and not v5.get.called


def test_project_latest_per_workflow_and_only_selected_fields(api):
    expect, invoke, v5, calls = api
    v5.get.return_value = PR
    old = {**RUN, "workflow_run_id": "999", "run_number": 1}
    other = {**RUN, "workflow_id": "8", "workflow_run_id": "222", "workflow_name": "lint", "status": "RUNNING"}
    expect("runs", page([old, other, RUN]), query=checkq())
    expect("runs/111", DETAIL)
    expect("runs/222", {**other, "attempt": 1})
    result = invoke(actions.pr_checks, "42", "--json", "workflow,state", runner=_split_runner())
    assert result.exit_code == 8 and "pending" in result.stderr
    assert json.loads(result.stdout) == [
        {"workflow": "build", "state": "COMPLETED"},
        {"workflow": "lint", "state": "RUNNING"},
    ]
    assert calls == [("GET", "runs"), ("GET", "runs/111"), ("GET", "runs/222")]


@pytest.mark.parametrize("created", ["2024-01-01", ">=2024-01-01", "2023-12-31..2024-01-01", "2024-01-01..*"])
def test_created_utc_before_pagination(api, created):
    expect, invoke, _, _ = api
    expect(
        "runs",
        page(
            [
                {**RUN, "workflow_run_id": "old", "start_time": 1703980000},
                {**RUN, "start_time": 1704067200123},
                {**RUN, "workflow_run_id": "wrong-sha", "head_sha": OTHER, "start_time": 1704067200},
            ]
        ),
        query=q(limit="100"),
    )
    result = invoke(actions.run, "list", "--created", created, "-c", SHA, "-L1", "--json", "databaseId,startedAt")
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == [{"databaseId": "111", "startedAt": "2024-01-01T00:00:00.123000Z"}]


def test_created_rejects_invalid_and_unverifiable_dates(api):
    expect, invoke, _, calls = api
    assert invoke(actions.run, "list", "--created", "2023-02-29").exit_code == 2
    assert not calls
    expect("runs", page([RUN]), query=q(limit="100"))
    result = invoke(actions.run, "list", "--created", "2024-01-01")
    assert isinstance(result.exception, APIError) and not result.output


@pytest.mark.parametrize("one_job", [True, False])
def test_failed_log_pages_are_bounded_and_rechecked(api, one_job):
    expect, invoke, _, calls = api
    job = {**JOB, "steps": [*JOB["steps"], {"id": "skip", "name": "ok", "status": "COMPLETED"}]}
    expect("runs/111", DETAIL)
    if one_job:
        expect("runs/111/jobs/job-a", job)
    else:
        expect("runs/111/jobs", {"total_count": 1, "jobs": [job]})
    expect(
        "runs/111/jobs/job-a/logs",
        {"log": SYNTHETIC, "has_more": True, "start_offset": 3, "end_offset": 8},
        method="POST",
        body={"step_id": "step-a", "offset": 0, "limit": 5, "sort": "desc"},
    )
    expect("runs/111", DETAIL)
    args = ("-j", "job-a") if one_job else ()
    result = invoke(actions.run, "view", "111", "--log-failed", "-L5", "--sort", "desc", *args)
    assert result.exit_code == 0, result.exception
    logs = json.loads(result.output)["failed_logs"]
    assert len(logs) == 1 and logs[0]["next_offset"] == 3 and logs[0]["log"] == "[REDACTED]"
    assert len(calls) == 4


def test_failed_log_limit_or_changed_attempt_never_emits_partial_logs(api):
    expect, invoke, _, _ = api
    expect("runs/111", DETAIL)
    steps = [{**JOB["steps"][0], "id": str(i)} for i in range(17)]
    expect("runs/111/jobs", {"total_count": 1, "jobs": [{**JOB, "steps": steps}]})
    result = invoke(actions.run, "view", "111", "--log-failed")
    assert isinstance(result.exception, APIError) and not result.output
    expect("runs/111", DETAIL)
    expect("runs/111/jobs", {"total_count": 1, "jobs": [JOB]})
    expect(
        "runs/111/jobs/job-a/logs",
        {"log": "private", "has_more": False, "start_offset": 0, "end_offset": 1},
        method="POST",
        body={"step_id": "step-a", "offset": 0, "limit": 20, "sort": "asc"},
    )
    expect("runs/111", {**DETAIL, "attempt": 3})
    result = invoke(actions.run, "view", "111", "--log-failed")
    assert isinstance(result.exception, APIError) and not result.output


def test_checks_extended_projection_and_required_gate(api):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    for _ in range(2):
        expect("runs", page([RUN]), query=checkq())
        expect("runs/111", {**DETAIL, "title": "test", "start_time": 1704067200, "end_time": 1704067201000})
    result = invoke(
        actions.pr_checks, "https://gitcode.com/o/r/pulls/42", "--json", "name,bucket,description,startedAt,completedAt"
    )
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == [
        {
            "name": "build",
            "bucket": "pass",
            "description": "test",
            "startedAt": "2024-01-01T00:00:00Z",
            "completedAt": "2024-01-01T00:00:01Z",
        }
    ]
    for _ in range(2):
        expect("runs", page([RUN]), query=checkq())
        expect("runs/111", DETAIL)
    result = invoke(actions.pr_checks, "42", "--required", "--json", "name,workflow,bucket")
    assert json.loads(result.output) == [{"name": "GitCode CI gate", "workflow": None, "bucket": "pass"}]


def test_checks_watch_progress_and_final_template(api):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    for status in ("RUNNING", "COMPLETED", "COMPLETED"):
        expect("runs", page([RUN]), query=checkq())
        expect("runs/111", {**DETAIL, "status": status})
    result = invoke(
        actions.pr_checks,
        "42",
        "--watch",
        "-i1",
        "--timeout",
        "5",
        "--json",
        "bucket",
        "-t",
        "{{range .}}{{.bucket}}{{end}}",
        runner=_split_runner(),
    )
    assert result.exit_code == 0 and result.stdout == "pass" and "pending" in result.stderr
    assert v5.get.call_count == 4


def test_checks_watch_fail_fast_with_pending(api):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    other = {**RUN, "workflow_id": "8", "workflow_run_id": "222", "status": "RUNNING"}
    expect("runs", page([RUN, other]), query=checkq())
    expect("runs/111", {**DETAIL, "status": "FAILED"})
    expect("runs/222", {**other, "attempt": 1})
    result = invoke(actions.pr_checks, "42", "--watch", "--fail-fast", "--json", "bucket", runner=_split_runner())
    assert result.exit_code == 1 and json.loads(result.stdout) == [{"bucket": "fail"}, {"bucket": "pending"}]


def test_checks_watch_waits_for_remaining_jobs_without_fail_fast(api, monkeypatch):
    expect, invoke, v5, _ = api
    v5.get.return_value = PR
    for status in ("RUNNING", "COMPLETED"):
        other = {**RUN, "workflow_id": "8", "workflow_run_id": "222", "status": status}
        expect("runs", page([RUN, other]), query=checkq())
        expect("runs/111", {**DETAIL, "status": "FAILED"})
        expect("runs/222", {**other, "attempt": 1})
    query = MagicMock(return_value=["fail", "pass"])
    monkeypatch.setattr(actions, "apply_jq", query)
    result = invoke(
        actions.pr_checks,
        "42",
        "--watch",
        "-i1",
        "--timeout",
        "4",
        "--json",
        "bucket",
        "-q",
        ".[].bucket",
        runner=_split_runner(),
    )
    assert result.exit_code == 1 and result.stdout == "fail\npass\n"
    query.assert_called_once_with([{"bucket": "fail"}, {"bucket": "pass"}], ".[].bucket")


def test_checks_required_never_labels_optional_workflows_as_required(api):
    expect, invoke, v5, _ = api
    v5.get.return_value = {
        **PR,
        "mergeable_state": {"merge_request_switch": {"only_allow_merge_if_pipeline_succeeds": False}},
    }
    expect("runs", page([RUN]), query=checkq())
    expect("runs/111", {**DETAIL, "status": "FAILED"})
    result = invoke(actions.pr_checks, "42", "--required", "--json", "workflow", runner=_split_runner())
    assert result.exit_code == 3 and not result.stdout and "individual requirements" in result.stderr


def test_checks_watch_head_change_and_timeout(api):
    expect, invoke, v5, _ = api
    changed = {**PR, "head": {"sha": OTHER}}
    v5.get.side_effect = [PR, PR, changed, changed, PR, PR]
    for sha in (SHA, OTHER, SHA):
        expect("runs", page([{**RUN, "head_sha": sha}]), query=checkq())
        expect("runs/111", {**DETAIL, "head_sha": sha, "status": "RUNNING"})
    result = invoke(actions.pr_checks, "42", "--watch", "-i1", "--timeout", "5", runner=_split_runner())
    assert "head changed" in str(result.exception) and not result.stdout
    result = invoke(actions.pr_checks, "42", "--watch", "--timeout", "1", runner=_split_runner())
    assert "timed out" in str(result.exception) and not result.stdout


def test_checks_target_resolution_and_web(api, monkeypatch):
    _, invoke, v5, calls = api
    browser = MagicMock()
    monkeypatch.setattr(actions, "open_in_browser", browser)
    monkeypatch.setattr(actions, "resolve_pr_identifier_or_current_branch", lambda arg: arg or "topic")
    client = MagicMock()
    client.get.return_value = [{"number": 42, "head": {"ref": "topic"}}]
    monkeypatch.setattr(AppContext, "client", lambda _: client)
    assert invoke(actions.pr_checks, "-w").exit_code == 0
    browser.assert_called_once_with("https://gitcode.com/o/r/pulls/42")
    client.get.return_value *= 2
    assert isinstance(invoke(actions.pr_checks, "topic", "-w").exception, APIError)
    for args in [("--fail-fast",), ("-i1",), ("--web", "--watch"), ("--timeout", "5")]:
        assert invoke(actions.pr_checks, "42", *args).exit_code == 2
    assert not calls and not v5.get.called
