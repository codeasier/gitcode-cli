"""Exercise the registered tree, including help paths that must never execute a command."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.commands.help import TOPICS, walk_commands
from gitcode_cli.context import AppContext
from gitcode_cli.gh_proxy import ProxyError, select_target, validate_gitcode_command


@pytest.mark.parametrize("topic", [*TOPICS, "reference", "", "pr view", "repo delete", "ssh-key delete"])
def test_help_never_executes_commands(topic, monkeypatch):
    monkeypatch.setattr(AppContext, "client", lambda _: pytest.fail("help attempted an API request"))
    runner = CliRunner()
    result = runner.invoke(main, ["help", *topic.split()])
    assert result.exit_code == 0, result.output
    if topic in TOPICS:
        assert TOPICS[topic] in result.output
    elif topic == "reference":
        assert "gc ssh-key delete:" in result.output
    else:
        assert result.output == runner.invoke(main, [*topic.split(), "--help"]).output


def test_invalid_help_is_read_only():
    result = CliRunner().invoke(main, ["help", "repo", "delete", "owner/repo"])
    assert result.exit_code == 2
    assert "Unknown help topic" in result.output


def test_registered_help_and_aliases():
    runner = CliRunner()
    for path, ctx in walk_commands(click.Context(main, info_name="gc")):
        result = runner.invoke(main, [*path.split()[1:], "--help"])
        assert result.exit_code == 0, (path, result.output, result.exception)
        assert "USAGE" in result.output, path
        if isinstance(ctx.command, click.Group):
            for name, child in ctx.command.commands.items():
                if not child.hidden and name == child.name:
                    assert f"{name}:" in result.output, (path, name)


@pytest.mark.parametrize("shell", ["bash", "fish", "zsh", "powershell"])
def test_shell_option(shell):
    runner = CliRunner()
    result = runner.invoke(main, ["completion", "-s", shell], prog_name="gitcode")
    assert result.exit_code == 0, result.output
    assert "gitcode" in result.output
    if shell == "powershell":
        assert "Register-ArgumentCompleter" in result.output
        assert "'gc issue create'" in result.output
        assert "--token " not in result.output
    assert runner.invoke(main, ["completion", shell, "--shell", shell]).exit_code == 2


def test_local_licenses():
    result = CliRunner().invoke(main, ["licenses"])
    assert result.exit_code == 0
    assert "click " in result.output and "httpx " in result.output


def test_proxy_group_selector_and_checkout_alias():
    for args in (["co", "https://gitcode.com/o/r/pull/1"], ["pr", "-Rgitcode.com/o/r", "view", "1"]):
        assert select_target(args, {}) == "gitcode"
        validate_gitcode_command(args)
    with pytest.raises(ProxyError):
        validate_gitcode_command(["issue", "-R", "o/r", "unknown"])
    with pytest.raises(ProxyError):
        select_target(["pr", "-R", "github.com/o/r", "view", "https://gitcode.com/o/r/pull/1"], {})


def test_context_repr_does_not_include_credentials():
    assert "synthetic-secret" not in repr(AppContext("synthetic-secret", "o/r"))


def test_registered_ssh_key_uses_root_context(monkeypatch):
    monkeypatch.setattr("gitcode_cli.services.keys.SSHKeyService.list_page", lambda *_: [])
    result = CliRunner().invoke(main, ["ssh-key", "ls"])
    assert result.exit_code == 0, result.exception


def test_boolean_spellings_and_operands():
    from gitcode_cli.helptext import _boolean_arguments

    command = main.commands["repo"].commands["edit"]
    ctx = click.Context(command)
    args = ["--description", "--enable-issues=false", "--enable-issues=false", "--", "--enable-issues=true"]
    assert _boolean_arguments(command, ctx, args) == [
        "--description",
        "--enable-issues=false",
        "--disable-issues",
        "--",
        "--enable-issues=true",
    ]
    result = CliRunner().invoke(main, ["browse", "-R", "o/r", "--wiki=false", "--no-browser=true"])
    assert result.output.strip() == "https://gitcode.com/o/r"


def test_disabled_confirmation_never_deletes(monkeypatch):
    monkeypatch.setattr(AppContext, "client", lambda _: pytest.fail("unexpected mutation"))
    result = CliRunner().invoke(main, ["repo", "delete", "o/r", "--yes=false"], input="n\n")
    assert result.exit_code == 1, result.output
    assert "Delete repository" in result.output


def test_browser_project_page():
    result = CliRunner().invoke(main, ["browse", "-R", "team/repo", "-p", "-n"])
    assert result.output.strip() == "https://gitcode.com/org/team/kanban"


def test_web_login_and_refresh_only_replace_matching_identity(tmp_config_dir, monkeypatch):
    from gitcode_cli.config import get_token

    opened = []
    monkeypatch.setattr("gitcode_cli.commands.auth.open_in_browser", opened.append)
    monkeypatch.setattr("gitcode_cli.commands.auth._verified_login", lambda s: "other" if s == "wrong" else "owner")
    runner = CliRunner()
    assert runner.invoke(main, ["auth", "login", "--web", "--with-token"]).exit_code == 2
    assert not opened
    result = runner.invoke(main, ["auth", "login", "--web"], input="initial\n")
    assert result.exit_code == 0 and "initial" not in result.output
    assert opened == ["https://gitcode.com/setting/token-classic"]
    assert runner.invoke(main, ["auth", "refresh"], input="wrong\n").exit_code == 1
    assert get_token() == "initial"
    result = runner.invoke(main, ["auth", "refresh", "-h", "gitcode.com"], input="replacement\n")
    assert result.exit_code == 0 and "replacement" not in result.output
    assert get_token() == "replacement"
