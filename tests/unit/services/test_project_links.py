"""Preflight and serialized project writes, with no network or local account."""

import json

import httpx
import pytest

from gitcode_cli import rest_api
from gitcode_cli.errors import APIError
from gitcode_cli.services.project_links import prepare_projects

TOKEN = "synthetic-project-links-token"
FIRST = {"id": "301", "iid": 5, "name": "Release", "status": 0, "visibility": 1}
SECOND = dict(FIRST, id="409", iid=8, name="归档", status=1)
THIRD = dict(FIRST, id="503", iid=9, name="Other")


def page(*boards, opened=1, closed=1):
    return {"all_count": opened + closed, "open_count": opened, "close_count": closed, "content": list(boards)}


@pytest.fixture
def transport(monkeypatch):
    calls, responses = [], []

    def handler(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert request.url.host == "api.gitcode.com"
        assert request.url.path.startswith("/api/v5/org/acme/kanban/")
        assert TOKEN not in str(request.url) and TOKEN.encode() not in request.content
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    monkeypatch.setattr(rest_api, "open_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return calls, responses


def test_no_projects_needs_no_credentials_or_target(transport):
    assert prepare_projects("", "", "", "issue", (), ())(0) is None
    assert not transport[0]


@pytest.mark.parametrize("kind", ["issue", "pr"])
def test_titles_resolved_before_any_writes(transport, kind):
    calls, responses = transport
    responses.extend([page(SECOND), page(FIRST), {}, {}])
    apply = prepare_projects(TOKEN, "acme", "web", kind, ("Release",), ("归档",))
    assert [req.method for req in calls] == ["GET", "GET"]
    assert [dict(req.url.params) for req in calls] == [{"page": str(i), "per_page": "100"} for i in (1, 2)]
    assert apply(27) is None
    add, remove = calls[2:]
    assert add.method == "POST" and add.url.path.endswith("/301/add_item")
    assert remove.method == "DELETE" and remove.url.path.endswith("/409/remove_item")
    body = {"repo": "web", "issue_iids": [27] if kind == "issue" else [], "pr_iids": [27] if kind == "pr" else []}
    assert json.loads(add.content) == body
    assert json.loads(remove.content) == [body]
    assert not responses


@pytest.mark.parametrize(
    "args",
    [
        ("", "acme", "web", "issue", ("Release",), ()),
        (TOKEN, "acme/other", "web", "issue", ("Release",), ()),
        (TOKEN, "acme", "../web", "issue", ("Release",), ()),
        (TOKEN, "acme", "web%2fother", "issue", ("Release",), ()),
        (TOKEN, "acme", "web", "pull", ("Release",), ()),
        (TOKEN, "acme", "web", "issue", (" ",), ()),
        (TOKEN, "acme", "web", "issue", ("[REDACTED]",), ()),
        (TOKEN, "acme", "web", "issue", ("Release",), ("Release",)),
        (TOKEN, "acme", "web", "issue", (), ("Release", "Release")),
    ],
)
def test_bad_targets_make_no_requests(transport, args):
    with pytest.raises(APIError):
        prepare_projects(*args)
    assert not transport[0]


@pytest.mark.parametrize(
    "pages",
    [
        [page(FIRST), page(dict(SECOND, name="Release"))],
        [page(FIRST), page()],
        [page(FIRST), page(SECOND, opened=2)],
        [page(FIRST), page(FIRST)],
        [page(FIRST, dict(SECOND, iid=5))],
        [page(dict(FIRST, id="../999"), SECOND)],
        [page(dict(FIRST, name="release"), SECOND)],
        [page(FIRST, SECOND, opened=0)],
        [page(FIRST, dict(SECOND, status=0))],
    ],
)
def test_ambiguous_or_incomplete_catalog_never_writes(transport, pages):
    calls, responses = transport
    responses.extend(pages)
    with pytest.raises(APIError):
        prepare_projects(TOKEN, "acme", "web", "issue", ("Release",), ())
    assert all(req.method == "GET" for req in calls)


def test_missing_removal_blocks_addition_and_invalid_numbers(transport):
    calls, responses = transport
    responses.extend([page(FIRST, SECOND), page(FIRST, SECOND)])
    with pytest.raises(APIError, match="position 2"):
        prepare_projects(TOKEN, "acme", "web", "issue", ("Release",), ("Missing",))
    apply = prepare_projects(TOKEN, "acme", "web", "issue", (), ("Release",))
    for number in (True, 0, -1, "12", None):
        with pytest.raises(APIError, match="positive"):
            apply(number)
    assert [req.method for req in calls] == ["GET", "GET"]


@pytest.mark.parametrize("failure", [httpx.Response(403), httpx.ReadTimeout("private details"), {"error": "failed"}])
def test_partial_failure_stops_without_replay(transport, failure):
    calls, responses = transport
    responses.extend([page(FIRST, SECOND, THIRD, opened=2), {}, failure])
    apply = prepare_projects(TOKEN, "acme", "web", "pr", ("Release",), ("归档", "Other"))
    with pytest.raises(APIError, match="1/3 changes confirmed; remove at position 2 unconfirmed") as error:
        apply(27)
    assert "No rollback" in str(error.value) and "private details" not in str(error.value)
    assert [req.method for req in calls] == ["GET", "POST", "DELETE"]
    if isinstance(failure, httpx.Response):
        assert error.value.status_code == 403
