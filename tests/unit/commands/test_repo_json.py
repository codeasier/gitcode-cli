"""Structured output for repo view/list uses the same response-based field set."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.repo_json import REPOSITORY_FIELDS, project_repository

LEGACY_FIELDS = {"defaultBranch", "homepage", "stargazers", "forks", "openIssues", "license"}
GH_FIELDS = {
    "archivedAt",
    "createdAt",
    "defaultBranchRef",
    "deleteBranchOnMerge",
    "description",
    "forkCount",
    "hasDiscussionsEnabled",
    "hasIssuesEnabled",
    "hasWikiEnabled",
    "homepageUrl",
    "id",
    "isArchived",
    "isEmpty",
    "isFork",
    "isInOrganization",
    "isMirror",
    "isPrivate",
    "isTemplate",
    "licenseInfo",
    "name",
    "nameWithOwner",
    "owner",
    "parent",
    "primaryLanguage",
    "pushedAt",
    "repositoryTopics",
    "squashMergeAllowed",
    "sshUrl",
    "updatedAt",
    "url",
    "viewerCanAdminister",
    "viewerHasStarred",
    "viewerPermission",
    "viewerSubscription",
    "visibility",
    "watchers",
}


@pytest.fixture
def client(monkeypatch, tmp_config_dir):
    api = MagicMock()
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda _: api)
    return api


@pytest.fixture(params=["view", "list"])
def command(request):
    return request.param


@pytest.fixture
def invoke(command, client):
    def run(row, *flags):
        view = command == "view"
        args = ["repo", "view", "org/r"] if view else ["repo", "list"]
        client.get.return_value = row if view else [row]
        result = CliRunner().invoke(main, [*args, *flags], catch_exceptions=False)
        return result

    return run


def test_help_bare_json_and_missing_data_share_field_set(invoke, client, command):
    fields = LEGACY_FIELDS | GH_FIELDS
    assert set(REPOSITORY_FIELDS) == fields
    if command == "view":
        fields.add("stargazerCount")
    help_text = invoke({}, "--help").output
    section = help_text.split("JSON FIELDS\n")[1].split("\n\n")[0]
    assert {name.strip() for name in section.split(",")} == fields
    assert "evidence is null" in help_text
    bare = invoke({}, "--json")
    assert bare.exit_code == 1
    assert set(bare.output.strip().removeprefix("Available fields: ").split(", ")) == fields
    client.get.assert_not_called()
    emitted = json.loads(invoke({}, "--json", ",".join(sorted(fields))).output)
    expected = dict.fromkeys(fields)
    assert emitted in (expected, [expected])
    client.get.assert_called_once()


def test_legacy_aliases_and_nested_json(invoke, client):
    row = {
        "default_branch": "dev",
        "homepage": "https://example.invalid",
        "stargazers_count": 0,
        "forks_count": "3",
        "watchers_count": 0,
        "open_issues_count": 5,
        "license": "Apache_License_v2.0",
        "created_at": "2025-01-01",
        "pushed_at": "2025-03-01",
        "namespace": {"type": "group", "path": "org"},
        "has_issue": 0,
        "permission": {"admin": 0, "push": True, "pull": 1},
        "watched": False,
        "status": "start",
    }
    expected = {
        "defaultBranch": "dev",
        "defaultBranchRef": {"name": "dev"},
        "homepage": row["homepage"],
        "homepageUrl": row["homepage"],
        "stargazers": 0,
        "forks": 3,
        "forkCount": 3,
        "watchers": {"totalCount": 0},
        "openIssues": 5,
        "license": row["license"],
        "licenseInfo": {"name": row["license"]},
        "createdAt": row["created_at"],
        "pushedAt": row["pushed_at"],
        "isInOrganization": True,
        "isArchived": False,
        "hasIssuesEnabled": False,
        "viewerCanAdminister": False,
        "viewerPermission": "WRITE",
        "viewerSubscription": "UNSUBSCRIBED",
    }
    actual = json.loads(invoke(row, "--json", ",".join(expected)).output)
    assert actual in (expected, [expected])
    client.get.assert_called_once()


@pytest.mark.parametrize(
    ("row", "visibility", "private"),
    [
        ({"private": False}, None, False),
        ({"public": 0}, None, None),
        ({"private": 0, "internal": False}, "PUBLIC", False),
        ({"visibility": "private"}, "PRIVATE", True),
        ({"internal": True}, "INTERNAL", False),
        ({"private": 1, "public": 1}, None, None),
        ({"private": 0, "visibility": "private"}, None, None),
        ({"private": "false"}, None, None),
        ({"internal": 0, "private": 0, "public": 0}, None, None),
    ],
)
def test_visibility_needs_consistent_evidence(row, visibility, private):
    result = project_repository(row)
    assert result["visibility"] == visibility
    assert result["isPrivate"] is private


def test_bad_types_and_unrelated_evidence_stay_unknown():
    row = {
        "watchers_count": False,
        "stargazers_count": -1,
        "forks_count": 1.0,
        "fork": "false",
        "open_issues_count": True,
        "has_issue": 1,
        "has_issues": 0,
        "has_wiki": "0",
        "owner": {"name": "Display"},
        "namespace": {"type": "other", "starred": True, "empty_repo": False},
        "watched": "false",
        "permission": {"pull": 1},
        "relation": "master",
        "gitee": {"watch": 100, "star": 100},
        "parent": {"full_name": "team/first"},
        "parentfull_name": "team/second",
    }
    projected = project_repository(row)
    assert projected.pop("stargazers") == -1
    owner = projected.pop("owner")
    assert owner == {"name": "Display", "id": None, "is_bot": None, "login": None}
    assert all(value is None for value in projected.values())


def test_inline_flags_only_use_explicit_values():
    row = {
        "namespace": {"type": "user"},
        "permission": {"admin": 1},
        "watched": True,
        "starred": 0,
        "has_discussion": 0,
        "has_wiki": 1,
        "empty_repo": False,
        "is_mirror": 0,
        "is_template": 1,
        "merge_request_setting": {"disable_squash_merge": 0, "delete_source_branch_when_merged": 1},
        "license": {"name": "MIT License", "spdx_id": "MIT"},
        "archived_at": "2026-01-02",
        "status": "close",
    }
    result = project_repository(row)
    assert result["viewerPermission"] == "ADMIN"
    assert result["viewerSubscription"] == "SUBSCRIBED"
    assert result["licenseInfo"] == {"name": "MIT License", "spdxId": "MIT"}
    assert result["archivedAt"] == "2026-01-02"
    for field in ("viewerHasStarred", "isInOrganization", "hasDiscussionsEnabled", "isEmpty", "isMirror"):
        assert result[field] is False
    for field in ("viewerCanAdminister", "hasWikiEnabled", "isTemplate", "squashMergeAllowed", "deleteBranchOnMerge"):
        assert result[field] is True


def test_jq_template_projection_and_standalone_modes(invoke, client):
    row = {"name": "secret", "watchers_count": 4, "permission": {"admin": False, "push": 0, "pull": True}}
    fields = "watchers,viewerPermission"
    query = 'if type == "array" then .[] else . end | [.watchers.totalCount,.viewerPermission,.name]'
    result = invoke(row, "--json", fields, "--jq", query)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == [4, "READ", None]
    assert json.loads(invoke(row, "-q", query).output) == [4, "READ", "secret"]
    template = "{{.watchers.totalCount}}:{{.viewerPermission}}"
    selected = invoke(row, "--json", fields, "-t", template)
    standalone = invoke(row, "--template", template)
    assert selected.exit_code == standalone.exit_code == 0
    assert selected.output == standalone.output
    assert selected.output.splitlines() == ["4:READ"]
    projected = invoke(row, "--json", fields, "-t", "{{.name}}")
    assert projected.exit_code == 0 and "secret" not in projected.output
    assert client.get.call_count == 5


@pytest.mark.parametrize("flags", [("--json", "name,typo"), ("-q", ".", "-t", "{{.name}}"), ("-q", "")])
def test_invalid_formats_fail_before_lookup(invoke, client, flags):
    assert invoke({}, *flags).exit_code == 2
    client.get.assert_not_called()
