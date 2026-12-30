"""Offline contracts for direct GitCode browsing and catalog commands."""

from inspect import signature
from unittest.mock import Mock

import click
import pytest
from click.testing import CliRunner

from gitcode_cli.commands.browse import browse_cmd
from gitcode_cli.commands.label import label_group
from gitcode_cli.commands.org import org_group
from gitcode_cli.compat.registry import CompatStatus, iter_entries
from gitcode_cli.errors import APIError, RepoResolutionError


@pytest.fixture
def app(monkeypatch):
    app = Mock(repo="example/project")
    monkeypatch.setattr("gitcode_cli.commands.browse.open_in_browser", app.browser)
    monkeypatch.setattr("gitcode_cli.commands.label.open_in_browser", app.browser)
    return app


def browse(app, *args):
    runner = CliRunner(**({"mix_stderr": False} if "mix_stderr" in signature(CliRunner).parameters else {}))
    return runner.invoke(browse_cmd, args, obj={"app": app})


@pytest.mark.parametrize(
    "args,suffix",
    [
        ([], ""),
        (["-a"], "/actions"),
        (["--actions"], "/actions"),
        (["-r"], "/releases"),
        (["--wiki"], "/wiki"),
        (["-s"], "/setting"),
        (["217"], "/issues/217"),
        (["!217"], "/pull/217"),
        (["77507cd"], "/commit/77507cd"),
        (["-c", "abcdef12"], "/commit/abcdef12"),
        (["-b", "fix/new"], "/tree/fix/new"),
        (["./123", "-b", "fix/new"], "/blob/fix/new/123"),
        (["script/", "-b", "main"], "/tree/main/script"),
        (["dir/文 #?%.py:312", "-c", "77507cd"], "/blob/77507cd/dir/%E6%96%87%20%23%3F%25.py#L312"),
    ],
)
def test_print_without_browser_or_network(app, args, suffix):
    result = browse(app, "-n", *args)
    assert result.exit_code == 0, result.output
    assert result.output == f"https://gitcode.com/example/project{suffix}\n"
    assert not app.mock_calls


def test_open_file_on_repository_default(app):
    app.client.return_value.get.return_value = {"default_branch": "stable"}
    result = browse(app, "-R", "gitcode.com/o/r", "README.md")
    assert result.exit_code == 0 and not result.output
    app.client.return_value.get.assert_called_once_with("/repos/o/r")
    app.browser.assert_called_once_with("https://gitcode.com/o/r/blob/stable/README.md")


@pytest.mark.parametrize("repo", [None, {}, {"default_branch": "../x"}])
def test_bad_default_never_opens_browser(app, repo):
    app.client.return_value.get.return_value = repo
    result = browse(app, "file")
    assert result.exit_code == 1 and "--branch" in result.stderr
    app.browser.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["-s", "-r"],
        ["-w", "file"],
        ["-b", "main", "-c", "abcdef1"],
        ["-b", "../bad"],
        ["-c", "HEAD"],
        ["file:0"],
        ["dir:2/"],
        ["/tmp/x"],
        ["dir/../x"],
        ["a\\b"],
        ["a\nb"],
        ["https://other.invalid/a"],
        ["--blame"],
        ["--blame", "dir/"],
        ["--actions", "-r"],
        ["--actions", "file"],
        ["--projects", "--settings"],
    ],
)
def test_invalid_destination_has_no_side_effects(app, args):
    assert browse(app, *args).exit_code == 2
    assert not app.mock_calls


def test_foreign_host_rejected(app):
    assert isinstance(browse(app, "-R", "github.com/o/r").exception, RepoResolutionError)
    assert not app.mock_calls


def test_blame_file_entry_keeps_stdout_clean(app):
    result = browse(app, "--blame", "src/a b.py:12", "-b", "main", "-n")
    assert result.exit_code == 0
    assert result.stdout == "https://gitcode.com/example/project/blob/main/src/a%20b.py#L12\n"
    assert "Blame" in result.stderr
    assert not app.mock_calls


def test_blame_numeric_filename(app):
    app.client.return_value.get.return_value = {"default_branch": "trunk"}
    result = browse(app, "--blame", "217")
    assert result.exit_code == 0 and "Blame" in result.stderr
    app.browser.assert_called_once_with("https://gitcode.com/example/project/blob/trunk/217")


@pytest.mark.parametrize("flag", ["--web", "-w"])
def test_label_web_documents_next_click(app, flag):
    result = CliRunner().invoke(label_group, ["ls", "-R", "o/r", flag], obj={"app": app})
    assert result.exit_code == 0 and "Labels" in result.output
    app.browser.assert_called_once_with("https://gitcode.com/o/r/issues")
    app.client.assert_not_called()


@pytest.mark.parametrize("args", [["--json", "id"], ["--sort", "name"], ["-S", "bug"], ["-L", "30"], ["-q", "."]])
def test_label_web_rejects_ignored_options(app, args):
    result = CliRunner().invoke(label_group, ["list", "--web", *args], obj={"app": app})
    assert result.exit_code == 2 and "--web" in result.output
    assert not app.mock_calls


def test_label_alias_and_inherited_repo(app):
    app.repo = None
    app.client.return_value.get.return_value = []
    result = CliRunner().invoke(label_group, ["-R", "o/r", "ls", "--json", "name"], obj={"app": app})
    assert result.exit_code == 0 and result.output.strip() == "[]"
    assert app.client.return_value.get.call_args.args[0] == "/repos/o/r/labels"


def test_conflicting_label_selectors_before_write(app):
    app.repo = None
    args = ["-R", "o/r", "delete", "bug", "-R", "other/repo", "--yes"]
    assert CliRunner().invoke(label_group, args, obj={"app": app}).exit_code == 2
    assert not app.mock_calls


@pytest.mark.parametrize("bad", [123, "bad\nrow", "\x1b[31mred", " padded"])
def test_org_login_must_be_one_printable_string(app, bad):
    app.client.return_value.get.return_value = [{"login": "good"}, {"login": bad}]
    result = CliRunner().invoke(org_group, ["ls", "-L", "2"], obj={"app": app})
    assert isinstance(result.exception, APIError) and not result.output


def test_direct_registry_matches_options():
    commands = {"browse": browse_cmd}
    for group in (label_group, org_group):
        commands.update({f"{group.name} {key}": cmd for key, cmd in group.commands.items() if key != "ls"})
    for path, cmd in commands.items():
        rows = [row for row in iter_entries() if row.command == path]
        assert any(row.flag is None for row in rows)
        assert all(not row.proxy_allowed for row in rows)
        expected = {opt for param in cmd.params if isinstance(param, click.Option) for opt in param.opts}
        actual = {
            opt
            for row in rows
            if row.flag and row.status == CompatStatus.IMPLEMENTED
            for opt in (row.flag, *row.aliases)
        }
        assert actual == expected, path
