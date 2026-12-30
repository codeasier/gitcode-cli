from __future__ import annotations

import json
from unittest.mock import MagicMock, call

import pytest
from click.testing import CliRunner

from gitcode_cli.commands import ruleset
from gitcode_cli.context import AppContext
from gitcode_cli.errors import RepoResolutionError


@pytest.fixture
def api(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(AppContext, "client", lambda self: client)
    return client


def run(*args, repo="org/demo", text=None):
    return CliRunner().invoke(ruleset.ruleset_group, args, obj=AppContext(token="fake", repo=repo), input=text)


def test_list(api):
    api.get.return_value = [{"name": "main", "updated_at": "today"}, {"name": "release/*"}]
    result = run("-R", "team/pkg", "list", "-L", "1")
    assert result.output == "main\ttoday\n"
    api.get.assert_called_once_with("/repos/team/pkg/protect_branches")


def test_origin_and_empty_list(api, monkeypatch):
    monkeypatch.setattr(ruleset, "resolve_origin_target", lambda: "org/test")
    api.get.return_value = []
    assert "No repository branch protection" in run("list", repo=None).output
    api.get.assert_called_once_with("/repos/org/test/protect_branches")


def test_view(api):
    rule = {"name": "release/*", "no_one_can_push": True}
    api.get.return_value = rule
    result = run("view", "release/*", "-R", "gitcode.com/team/pkg")
    assert json.loads(result.output) == rule
    api.get.assert_called_once_with("/repos/team/pkg/protect_branches")
    api.get.return_value = [rule, {"name": "main"}]
    assert "no_one_can_push" in run("view", text="release/*\n").output
    assert run("view", "release/1").exit_code == 1


@pytest.mark.parametrize("payload", [None, {}, [None], [{"name": ""}], [], [{"name": "x"}] * 2])
def test_view_invalid_or_ambiguous(api, payload):
    api.get.return_value = payload
    result = run("view", "x")
    assert result.exit_code == 1
    assert "Error:" in result.output


def test_check_default(api):
    api.get.side_effect = [{"default_branch": "dev/v2"}, {"name": "dev/v2", "protected": False, "commit": {"id": "x"}}]
    result = run("check", "--default")
    assert json.loads(result.output) == {"name": "dev/v2", "protected": False}
    assert api.get.call_args_list == [call("/repos/org/demo"), call("/repos/org/demo/branches/dev%2Fv2")]


def test_check_current(api, monkeypatch):
    monkeypatch.setattr(ruleset, "get_current_git_branch", lambda: "main")
    api.get.return_value = {"name": "main", "protected": 1, "can_push": False}
    assert json.loads(run("check").output) == api.get.return_value
    assert run("check", "other").exit_code == 1
    api.get.return_value = {"name": "main"}
    assert run("check", "main").exit_code == 1


def test_invalid_arguments(api):
    assert run("check", "--default", "dev").exit_code == 2
    assert run("check", "../dev").exit_code == 1
    assert run("list", "--limit", "0").exit_code == 2
    assert isinstance(run("list", "-R", "github.com/org/demo").exception, RepoResolutionError)
    api.get.assert_not_called()


@pytest.mark.parametrize(
    ("args", "selection"),
    [
        (["list", "-w"], "desired branch"),
        (["view", "--web"], "desired branch"),
        (["view", "release/*", "-w"], "release/*"),
        (["check", "--web"], "current branch"),
        (["check", "--default", "-w"], "default branch"),
        (["check", "dev/v2", "--web"], "dev/v2"),
    ],
)
def test_web_opens_repository_with_navigation_only(api, monkeypatch, args, selection):
    browser = MagicMock()
    monkeypatch.setattr(ruleset, "open_in_browser", browser)
    monkeypatch.setattr(ruleset, "get_current_git_branch", lambda: pytest.fail("unexpected git lookup"))
    obj = {"app": AppContext(token="fake", repo="old/repo")}
    result = CliRunner().invoke(ruleset.ruleset_group, [*args, "-R", "gitcode.com/team/pkg"], obj=obj)
    assert result.exit_code == 0, result.output
    browser.assert_called_once_with("https://gitcode.com/team/pkg")
    assert "Branches" in result.output and "protection icon" in result.output and selection in result.output
    assert not api.mock_calls


def test_web_rejects_invalid_targets_and_unsupported_scopes(api, monkeypatch):
    browser = MagicMock()
    monkeypatch.setattr(ruleset, "open_in_browser", browser)
    assert isinstance(run("list", "-w", "-R", "github.com/team/pkg").exception, RepoResolutionError)
    assert run("check", "main", "--default", "-w").exit_code == 2
    assert run("check", "../main", "-w").exit_code == 1
    for command in ("list", "view"):
        assert run(command, "-w", "--org", "team").exit_code == 2
        assert run(command, "-w", "--parents").exit_code == 2
    browser.assert_not_called()
    assert not api.mock_calls
