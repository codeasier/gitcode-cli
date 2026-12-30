"""Exercise the project group in isolation with a synthetic HTTP transport."""

import json

import httpx
import pytest
from click.testing import CliRunner

from gitcode_cli import rest_api
from gitcode_cli.commands.project import project_group
from gitcode_cli.context import AppContext
from gitcode_cli.errors import APIError

BOARD = {"id": "811", "iid": 4, "name": "Plan", "status": 0, "visibility": 1}
PAGE = {"all_count": 1, "open_count": 1, "close_count": 0, "content": [BOARD]}
ITEM = {"id": 71, "number": 6, "title": "bug", "repo": {"full_name": "acme/web"}, "source_type": "issue"}
TOKEN = "synthetic-dashboard-token"


@pytest.fixture
def run(monkeypatch):
    calls = []

    def invoke(args, *responses, token=TOKEN, repo=None):
        def handler(request):
            assert request.url.host == "api.gitcode.com"
            assert request.url.path.startswith("/api/v5/org/acme/kanban/")
            assert request.headers.get("authorization") == (f"Bearer {token}" if token else None)
            assert "access_token" not in request.url.params
            calls.append(request)
            response = responses[len(calls) - 1]
            return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

        calls.clear()
        monkeypatch.setattr(rest_api, "open_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
        result = CliRunner().invoke(project_group, [*args, "--owner", "acme"], obj={"app": AppContext(token, repo)})
        assert len(calls) == len(responses), (result.output, result.exception)
        return result

    return invoke, calls


def test_list_and_view(run):
    invoke, calls = run
    result = invoke(["ls", "--format", "json"], PAGE, token="")
    assert json.loads(result.output) == {"projects": [BOARD]}
    assert dict(calls[0].url.params) == {"visibility": "1", "status": "0", "page": "1", "per_page": "30"}
    assert invoke(["list", "--closed"], PAGE).output == "4\topen\tPlan\n"
    assert "status" not in calls[0].url.params
    assert invoke(["view", "4"], PAGE, dict(BOARD, description="Hi")).output == "4\tPlan\nHi\n"
    assert calls[-1].url.path.endswith("/811/detail")
    assert isinstance(invoke(["view", "4"], PAGE, dict(BOARD, id="4")).exception, APIError)
    assert isinstance(invoke(["list"], dict(PAGE, content=[dict(BOARD, visibility=2)]), token="").exception, APIError)


def test_items_buffer_pages(run):
    invoke, calls = run
    result = invoke(["item-list", "4"], PAGE, [ITEM], [])
    assert result.output == "71\tissue\tacme/web#6\tbug\n"
    assert calls[-1].url.params["page"] == "2"
    result = invoke(["item-list", "4"], PAGE, [ITEM], [ITEM])
    assert isinstance(result.exception, APIError) and not result.output


def test_item_columns(run):
    invoke, _ = run
    args = ["item-list", "4", "-L", "1", "--field", "Status", "--field", "Other"]
    field = {"field_name": "Status", "value": {"value": "Ready"}}
    result = invoke(args, PAGE, [dict(ITEM, values=[field])])
    assert result.output.endswith("\tReady\t-\n")
    result = invoke(args, PAGE, [dict(ITEM, values=[field, field])])
    assert isinstance(result.exception, APIError) and not result.output


@pytest.mark.parametrize(("flags", "state"), [([], "closed"), (["--undo"], "open")])
def test_state_empty_success(run, flags, state):
    invoke, calls = run
    result = invoke(["close", "4", *flags], PAGE, httpx.Response(200))
    assert result.exit_code == 0, result.exception
    assert calls[-1].method == "PUT" and calls[-1].url.path.endswith("/811/state")
    assert json.loads(calls[-1].content) == {"state": state}


@pytest.mark.parametrize("kind", ["issues", "pulls"])
def test_membership(run, kind):
    invoke, calls = run
    expected = {"repo": "web", "issue_iids": [6] if kind == "issues" else [], "pr_iids": [6] if kind == "pulls" else []}
    result = invoke(["item-add", "4", "--url", f"https://gitcode.com/acme/web/{kind}/6"], PAGE, {})
    assert result.exit_code == 0, result.exception
    assert calls[-1].method == "POST" and calls[-1].url.path.endswith("/811/add_item")
    assert json.loads(calls[-1].content) == expected
    item = dict(ITEM, source_type="issue" if kind == "issues" else "merge_request")
    result = invoke(["item-delete", "4", "--id", "71"], PAGE, [item], {})
    assert result.exit_code == 0, result.exception
    assert calls[-1].method == "DELETE" and calls[-1].url.path.endswith("/811/remove_item")
    assert json.loads(calls[-1].content) == [expected]


def test_fail_closed(run):
    invoke, _ = run
    assert invoke(["close", "4"], token="").exit_code == 2
    assert invoke(["close", "4", "--owner", "other"]).exit_code == 2
    assert invoke(["list"], repo="acme/web").exit_code == 2
    assert invoke(["list", "-q", "."]).exit_code == 2
    assert invoke(["item-add", "4", "--url", "https://gitcode.com/other/web/issues/6"]).exit_code != 0
    assert (
        invoke(["item-delete", "4", "--id", "71"], PAGE, [dict(ITEM, repo={"full_name": "other/web"})]).exit_code != 0
    )
    assert invoke(["close", "4"], PAGE, httpx.Response(202)).exit_code != 0
    assert invoke(["close", "4"], PAGE, {"error": "no"}).exit_code != 0
    assert invoke(["close", "811"], PAGE).exit_code != 0


@pytest.mark.parametrize(
    ("args", "responses", "action"),
    [
        (["close", "4"], [PAGE, {}], "closed"),
        (["item-add", "4", "--url", "https://gitcode.com/acme/web/issues/6"], [PAGE, {}], "item added"),
        (["item-delete", "4", "--id", "71"], [PAGE, [ITEM], {}], "item removed"),
    ],
)
def test_write_filters(run, monkeypatch, args, responses, action):
    invoke, _ = run

    def jq(data, query):
        assert query == ".action" and data == {"owner": "acme", "iid": 4, "action": action}
        return [data["action"]]

    monkeypatch.setattr("gitcode_cli.formatters.apply_jq", jq)
    result = invoke([*args, "--format", "json", "-q", ".action"], *responses)
    assert result.exit_code == 0 and result.output == action + "\n"
    result = invoke([*args, "--format", "json", "-t", "{{.owner}}:{{.action}}"], *responses)
    assert result.exit_code == 0 and result.output == "acme:" + action
    assert invoke([*args, "-q", ".action"]).exit_code == 2
    assert invoke([*args, "--format", "json", "-q", ".", "-t", "{{.owner}}"]).exit_code == 2


def test_format_error_precedes_write(run, monkeypatch):
    invoke, _ = run

    def fail(*args):
        raise RuntimeError("invalid jq")

    monkeypatch.setattr("gitcode_cli.formatters.apply_jq", fail)
    assert isinstance(invoke(["close", "4", "--format", "json", "-q", "bad"]).exception, RuntimeError)
    result = invoke(["close", "4", "--format", "json", "-t", "{{.action}}"], PAGE, httpx.Response(403))
    assert not result.output and isinstance(result.exception, APIError)


def test_browser_routes(run, monkeypatch):
    invoke, _ = run
    opened = []
    monkeypatch.setattr("gitcode_cli.commands.project.open_in_browser", opened.append)
    assert invoke(["list", "--web"]).exit_code == 0
    assert invoke(["view", "4", "-w"]).exit_code == 0
    assert invoke(["view", "4", "-w", "--format", "json"]).exit_code == 2
    assert invoke(["list", "-w", "--owner", "../evil"]).exit_code == 2
    assert opened == ["https://gitcode.com/org/acme/kanban", "https://gitcode.com/org/acme/kanban/4"]


def test_observed_field_roundtrip(run):
    invoke, _ = run
    field = {"field_name": "Next step", "field_type": "text", "value": {"value": "Ship"}}
    item = dict(ITEM, values=[field])
    args = ["field-list", "4", "--format", "json"]
    result = invoke(args, PAGE, [item], [dict(item, id=72)], [])
    data = json.loads(result.output)
    assert data == {
        "observedOnly": True,
        "totalCount": 1,
        "fields": [{"id": "name:Next step", "name": "Next step", "type": "text"}],
    }
    result = invoke(["item-list", "4", "--field-id", data["fields"][0]["id"], "-L", "1"], PAGE, [item])
    assert result.output.endswith("\tShip\n")
    conflict = dict(item, id=72, values=[dict(field, field_type="date")])
    assert isinstance(invoke(args, PAGE, [item, conflict]).exception, APIError)
    assert invoke(["item-list", "4", "--field-id", "PVT_123"]).exit_code == 2


def test_query_before_limit_and_negative_terms(run):
    invoke, calls = run
    item = dict(
        ITEM,
        title="UI bug",
        assignees=[{"login": "ali"}],
        status="opened",
        labels=[{"name": "frontend"}],
        values=[{"field_name": "Status", "value": {"value": "Todo"}}],
    )
    query = 'assignee:Ali -status:Done "ui bug" repo:acme/web is:issue is:open label:frontend -is:pr'
    result = invoke(["item-list", "4", "--query", query, "-L", "1"], PAGE, [dict(item, id=72, assignees=[])], [item])
    assert result.output == "71\tissue\tacme/web#6\tUI bug\n"
    assert calls[-1].url.params["page"] == "2"
    for invalid in ["", 'title:"oops', "is:draft", "assignee:@me", "unknown:value"]:
        assert isinstance(invoke(["item-list", "4", "--query", invalid]).exception, APIError)
