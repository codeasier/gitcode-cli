from __future__ import annotations

import json
import os
import subprocess
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, call

import click
import httpx
import pytest
from click.testing import CliRunner

from gitcode_cli import api_cache, config, rest_api, utils
from gitcode_cli.cli import main
from gitcode_cli.git_credential import credential


@pytest.fixture
def run(tmp_config_dir, tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("GC_", "GIT_")):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")

    def invoke(*args, code=0, stdin=""):
        result = CliRunner().invoke(main, args, input=stdin)
        assert result.exit_code == code, (result.exception, result.output)
        return result.output

    return invoke


def test_config_scope_and_login(run):
    assert run("config", "list") == "git_protocol=https\nprompt=enabled\neditor=\nbrowser=\n"
    run("config", "set", "prompt", "disabled")
    assert "--with-token" in run("auth", "login", code=1)
    run("auth", "login", "--with-token", "-p", "ssh", "--skip-ssh-key", "--insecure-storage", stdin="fake-pat")
    assert run("config", "get", "git_protocol") == "https\n"
    assert run("config", "ls", "--host=GitCode.COM") == "git_protocol=ssh\nprompt=disabled\neditor=\nbrowser=\n"
    run("config", "set", "prompt", "enabled", "-hgitcode.com")
    assert run("config", "get", "prompt", "-h", "gitcode.com") == "enabled\n"
    assert run("auth", "token", "--no-refresh", "-hgitcode.com") == "fake-pat\n"
    assert "fake-pat" not in run("auth", "status", "--no-refresh", "-hgitcode.com")
    run("auth", "logout", "--no-revoke", "--hostname", "gitcode.com")
    assert "token" not in config.load_config()
    assert run("config", "get", "git_protocol", "-hgitcode.com") == "ssh\n"


def test_config_never_exports_unknown_keys_or_invalid_values(run):
    original = {"token": "fake-pat", "settings": {"extra": "fake-pat"}}
    config.save_config(original)
    for args in (
        ("get", "accounts"),
        ("get", "token"),
        ("get", "fake-pat"),
        ("set", "api_host", "fake-pat"),
        ("set", "prompt", "fake-pat"),
        ("set", "git_protocol", "fake-pat"),
    ):
        assert "fake-pat" not in run("config", *args, code=1)
    assert "fake-pat" not in run("config", "list")
    assert config.load_config() == original
    for bad in ({"prompt": "fake-pat"}, "fake-pat"):
        config.save_config({"settings": bad})
        assert "fake-pat" not in run("config", "list", code=1)


@pytest.mark.parametrize("command", ["logout", "switch", "token", "status", "setup-git"])
def test_auth_host_rejects_every_invalid_occurrence(run, command):
    config.save_config({"token": "fake-pat"})
    message = run("auth", command, "-h", "fake-pat@gitcode.com", "--hostname=gitcode.com", code=2)
    assert "Only gitcode.com" in message and "fake-pat" not in message
    assert config.get_token() == "fake-pat"
    assert "--hostname" in run("auth", command, "--help")


def test_config_lock_host_and_account_toggle(run):
    original = {"accounts": {"alice": "mock-one", "bob": "mock-two"}, "active_account": "alice"}
    config.save_config(original)
    with config.edit_accounts():
        assert "locked" in run("config", "set", "prompt", "disabled", code=1)
    run("config", "set", "prompt", "disabled", "--host=foreign.invalid", "-hgitcode.com", code=2)
    assert config.load_config() == original
    run("auth", "switch", "-hGitCode.com")
    assert config.get_token() == "mock-two"


def test_setup_git_isolated_roundtrip(run, tmp_path):
    run("auth", "setup-git", code=1)
    run("auth", "setup-git", "--force", code=2)
    assert not (tmp_path / ".gitconfig").exists()
    run("auth", "setup-git", "--force", "--hostname=gitcode.com")
    saved = (tmp_path / ".gitconfig").read_bytes()
    config.save_config({"accounts": {"alice": "synthetic-token"}, "active_account": "alice"})
    run("auth", "setup-git")
    assert saved == (tmp_path / ".gitconfig").read_bytes()
    assert b"synthetic-token" not in saved
    assert b"https://gitcode.com" in saved
    result = subprocess.run(
        ["git", "credential", "fill"],
        input=b"protocol=https\nhost=gitcode.com\n\n",
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert b"username=alice" in result.stdout and b"password=synthetic-token" in result.stdout
    assert not result.stderr


@pytest.mark.parametrize(
    "request_data",
    [
        b"protocol=http\nhost=gitcode.com",
        b"protocol=https\nhost=other.invalid",
        b"protocol=https\nhost=gitcode.com:443",
        b"protocol=https\nhost=other.invalid\nhost=gitcode.com",
        b"protocol=https\nhost=gitcode.com\nusername=bob",
        b"protocol=https\nhost=gitcode.com\nurl=https://other.invalid",
        b"protocol=https\nhost=gitcode.com\r",
        b"protocol=https\nhost=gitcode.com\nmalformed",
    ],
)
def test_helper_rejects_mismatched_credentials(run, request_data):
    config.save_config({"accounts": {"alice": "synthetic-token"}, "active_account": "alice"})
    assert credential(BytesIO(request_data + b"\n\n")) == ""


def test_helper_override_and_invalid_token(run, monkeypatch):
    monkeypatch.setattr("gitcode_cli.commands.auth._verified_login", lambda token: "alice")
    monkeypatch.setenv("GC_TOKEN", "synthetic-token")
    request_data = b"protocol=https\nhost=gitcode.com\n\n"
    assert credential(BytesIO(request_data)) == "username=alice\npassword=synthetic-token\n\n"
    monkeypatch.setenv("GC_TOKEN", "synthetic-token\nhost=other.invalid")
    assert credential(BytesIO(request_data)) == ""
    assert "synthetic-token" not in run("auth", "status", "--no-refresh")


def test_setup_git_redacts_subprocess_failure(run, monkeypatch):
    monkeypatch.setenv("GC_TOKEN", "synthetic-token")

    def fail(args, **kwargs):
        assert "GC_TOKEN" not in kwargs["env"]
        assert all("synthetic-token" not in arg for arg in args)
        raise OSError("synthetic-token")

    monkeypatch.setattr("gitcode_cli.git_credential.subprocess.run", fail)
    error = run("auth", "setup-git", code=1)
    assert "Cannot configure" in error and "synthetic-token" not in error


def test_clear_cache_forces_fresh_api_response(run, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"count": len(requests)})

    monkeypatch.setattr(rest_api, "open_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("GC_TOKEN", "synthetic-token")
    args = ("api", "repos/org/project", "--cache", "1h")
    first = run(*args)
    assert run(*args) == first and len(requests) == 1
    assert "Removed 1" in run("config", "clear-cache")
    assert run(*args) != first and len(requests) == 2


def test_clear_cache_only_removes_api_entries(run):
    run("auth", "login", "--with-token", stdin="synthetic-token")
    original = config.CONFIG_PATH.read_bytes()
    directory = api_cache.cache_dir()
    assert "Removed 0" in run("config", "clear-cache")
    assert not directory.exists()
    directory.mkdir(parents=True, mode=0o700)
    managed = directory / ("a" * 64 + ".json")
    api_cache._store(managed, 0, rest_api.Page(200, {}, {"name": "example"}, True))
    assert managed.exists()
    untouched = [
        directory / ("b" * 64 + ".json"),
        directory / ("c" * 64 + ".json"),
        directory / ".tmp-012345",
        directory / "personal.json",
        directory.parent / managed.name,
    ]
    for path in untouched:
        path.write_bytes(managed.read_bytes())
    untouched[0].write_text("invalid")
    (directory / ("d" * 64 + ".json")).mkdir()
    assert "Removed 1" in run("config", "clear-cache")
    assert not managed.exists()
    assert all(path.is_file() for path in untouched)
    assert config.CONFIG_PATH.read_bytes() == original
    assert "Removed 0" in run("config", "clear-cache")


@pytest.mark.skipif(os.name != "posix", reason="link creation privileges")
def test_clear_cache_refuses_directory_links_and_ignores_linked_files(run, tmp_path):
    directory = api_cache.cache_dir()
    external = tmp_path / "external"
    external.mkdir()
    target = external / ("a" * 64 + ".json")
    api_cache._store(target, 20, rest_api.Page(200, {}, [], True))
    directory.parent.mkdir()
    directory.symlink_to(external, target_is_directory=True)
    assert "Refusing" in run("config", "clear-cache", code=1)
    directory.unlink()
    directory.mkdir()
    (directory / target.name).symlink_to(target)
    other = external / ("b" * 64 + ".json")
    api_cache._store(other, 20, rest_api.Page(200, {}, [], True))
    os.link(other, directory / other.name)
    assert "Removed 0" in run("config", "clear-cache")
    assert target.exists() and other.exists() and (directory / other.name).exists()


def test_programs_use_host_settings_without_shell_or_token(run, monkeypatch):
    run("config", "set", "editor", "vim")
    run("config", "set", "editor", "code --wait", "-hgitcode.com")
    run("config", "set", "browser", "firefox --new-tab")
    assert run("config", "get", "editor") == "vim\n"
    assert run("config", "get", "editor", "-hgitcode.com") == "code --wait\n"
    monkeypatch.setenv("GC_TOKEN", "synthetic-token")
    url = "https://gitcode.com/a/b?param=1&more=$(ignored)"
    calls = []

    def launch(argv, **kwargs):
        assert "GC_TOKEN" not in kwargs["env"] and not kwargs.get("shell")
        calls.append(argv)
        if argv[0] == "code":
            path = Path(argv[-1])
            assert path.read_text() == "original"
            path.write_text("new body")

    monkeypatch.setattr(utils.subprocess, "run", launch)
    assert utils.edit_text("original") == "new body"
    assert calls[0][:2] == ["code", "--wait"] and not Path(calls[0][-1]).exists()
    utils.open_in_browser(url)
    assert calls[1] == ["firefox", "--new-tab", url]
    with pytest.raises(click.ClickException):
        utils.open_in_browser("--profile=invalid")
    run("config", "set", "editor", "", "-hgitcode.com")
    monkeypatch.setattr(click, "edit", lambda: "default")
    assert utils.edit_text() == "default"


def test_reject_unsafe_programs_and_credential_echo(run):
    config.save_config({"token": "fake-pat"})
    for value in ["sh -c", "code;echo", "code\nfoo", "../editor", "fake-pat", "--wait", "code '"]:
        error = run("config", "set", "editor", "--", value, code=1)
        assert "fake-pat" not in error
    config.save_config({"token": "fake-pat", "settings": {"browser": "fake-pat"}})
    assert "fake-pat" not in run("config", "list", code=1)


def test_prompt_preference_preserves_explicit_inputs(run, monkeypatch):
    run("config", "set", "prompt", "disabled", "--host=gitcode.com")
    monkeypatch.setattr(click, "prompt", lambda *a, **kw: pytest.fail("unexpected prompt"))
    monkeypatch.setattr(click, "confirm", lambda *a, **kw: pytest.fail("unexpected confirmation"))
    assert utils.prompt_if_missing("provided", "title") == "provided"
    with pytest.raises(click.ClickException, match="disabled"):
        utils.prompt_if_missing(None, "title")
    with pytest.raises(click.ClickException, match="disabled"):
        utils.confirm("delete?", abort=True)


def test_clone_uses_host_then_global_protocol_and_keeps_arguments(run, monkeypatch):
    clone = MagicMock()
    monkeypatch.setattr("gitcode_cli.commands.repo._git_clone", clone)
    args = ("repo", "clone", "org/project", "dest", "--no-upstream", "--", "--depth", "1")
    run(*args)
    run("config", "set", "git_protocol", "ssh")
    run(*args)
    run("config", "set", "git_protocol", "https", "-hgitcode.com")
    run(*args)
    run("auth", "login", "--with-token", "-p", "ssh", stdin="synthetic-token")
    run(*args)
    https = call("https://gitcode.com/org/project.git", "dest", "--depth", "1")
    ssh = call("git@gitcode.com:org/project.git", "dest", "--depth", "1")
    assert clone.call_args_list == [https, ssh, https, ssh]


@pytest.mark.parametrize("title", [(), ("--title", "Explicit")])
def test_pr_create_uses_configured_editor_for_title_or_body(run, monkeypatch, title):
    run("config", "set", "editor", "code --wait")
    run("config", "set", "prompt", "disabled")

    def edit(argv, **kwargs):
        assert argv[:2] == ["code", "--wait"]
        Path(argv[-1]).write_text("Description" if title else "From editor\n\nDescription")

    monkeypatch.setattr(utils.subprocess, "run", edit)
    client = MagicMock()
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda self: client)
    result = run("pr", "-R", "org/project", "create", *title, "-e", "-B", "main", "-H", "feature", "--dry-run")
    data = json.loads(result)
    assert data["title"] == ("Explicit" if title else "From editor")
    assert data["body"] == "Description"
    assert not client.mock_calls


def test_disabled_prompt_skips_implicit_comment_editor_on_tty(run, monkeypatch):
    run("config", "set", "prompt", "disabled")
    tty = MagicMock()
    tty.stdin.isatty.return_value = True
    monkeypatch.setattr("gitcode_cli.commands.pr.sys", tty)
    monkeypatch.setattr(click, "edit", lambda *args: pytest.fail("unexpected editor"))
    client = MagicMock()
    user = {"id": "user-7", "login": "alice"}
    comment = {
        "id": 20,
        "user": user,
        "body": "original",
        "comment_type": "pr_comment",
        "created_at": "2026-10-30T10:00:00Z",
    }
    client.get.side_effect = [user, [comment]]
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda self: client)
    result = run("pr", "comment", "42", "-R", "org/project", "--edit-last", code=1)
    assert "Use --editor" in result
    client.patch.assert_not_called()


def test_extension_browse_stops_after_first_page_when_prompts_disabled(run, monkeypatch):
    run("config", "set", "prompt", "disabled")
    tty = MagicMock()
    tty.stdin.isatty.return_value = tty.stdout.isatty.return_value = True
    monkeypatch.setattr("gitcode_cli.commands.extension.sys", tty)
    monkeypatch.setattr(click, "prompt", lambda *args, **kw: pytest.fail("unexpected prompt"))
    discover = MagicMock(return_value=[])
    monkeypatch.setattr("gitcode_cli.commands.extension._discover", discover)
    run("extension", "browse")
    discover.assert_called_once()


def test_disabled_prompt_blocks_delete_but_allows_explicit_confirmation_and_preview(run, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda self: client)
    run("config", "set", "prompt", "disabled", "-hgitcode.com")
    assert "disabled" in run("repo", "delete", "org/project", code=1, stdin="y\n")
    assert not client.mock_calls
    run("repo", "delete", "org/project", "--yes")
    client.delete.assert_called_once_with("/repos/org/project")
    assert "Continue with the example?" in run("preview", "prompter", "confirm", stdin="n\n")


def test_confirmation_options_are_forwarded_without_inventing_defaults(run, monkeypatch):
    confirm = MagicMock(return_value=True)
    monkeypatch.setattr(click, "confirm", confirm)
    assert utils.confirm("Stop?", abort=True, err=True)
    assert utils.confirm("Delete?", default=False)
    assert confirm.call_args_list == [call("Stop?", abort=True, err=True), call("Delete?", default=False)]


def test_ruleset_requires_explicit_pattern_when_prompts_disabled(run, monkeypatch):
    monkeypatch.setattr("gitcode_cli.commands.ruleset._rules", lambda *args: [{"name": "main"}])
    run("config", "set", "prompt", "disabled")
    assert "Specify a branch pattern" in run("ruleset", "view", code=1, stdin="main\n")
    assert json.loads(run("ruleset", "view", "main")) == {"name": "main"}
