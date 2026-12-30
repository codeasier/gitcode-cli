from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from unittest.mock import Mock

import click
import pytest
from click.testing import CliRunner

from gitcode_cli.commands.alias import alias_group, expand_root_args
from gitcode_cli.commands.extension import extension_group


class Root(click.Group):
    def resolve_command(self, ctx, args):
        return super().resolve_command(ctx, expand_root_args(ctx, args))


@pytest.fixture
def client():
    return Mock()


@pytest.fixture
def launch(monkeypatch):
    call = Mock(side_effect=AssertionError("Unexpected extension execution"))
    monkeypatch.setattr("gitcode_cli.commands.extension.subprocess.call", call)
    return call


@pytest.fixture
def run(tmp_config_dir, client, launch):
    root = Root("gc", params=[click.Option(["-R", "--repo"])])
    root.add_command(alias_group)
    root.add_command(extension_group)

    @root.command()
    @click.argument("words", nargs=-1)
    def show(words):
        click.echo(repr(words))

    runner = CliRunner()

    def invoke(*args, stdin=None, code=0):
        app = Mock()
        app.client.return_value = client
        result = runner.invoke(root, list(args), input=stdin, obj={"app": app}, catch_exceptions=False)
        assert result.exit_code == code, result.output
        return result.output.strip()

    return invoke


def test_alias_roundtrip(run):
    run("alias", "set", "a", "-", stdin='show "$2" x=$1 $2\n')
    assert run("-R", "a/b", "a", "a b", "$(false)", "tail") == "('$(false)', 'x=a b', '$(false)', 'tail')"
    assert "Missing argument" in run("a", "one", code=2)
    run("alias", "set", "alias mine", "show 'two words'")
    assert run("alias", "mine", "next") == "('two words', 'next')"
    exported = run("alias", "ls")
    run("alias", "delete", "--all")
    assert not run("alias", "list")
    run("alias", "import", "-", stdin=exported)
    assert exported == run("alias", "list")
    run("alias", "set", "a", "show", code=1)
    run("alias", "set", "a", "show", "--clobber")
    assert run("a", "two words") == "('two words',)"
    run("alias", "delete", "a")
    run("alias", "delete", "a", code=1)
    run("alias", "delete", "--all", "a", code=2)
    run("alias", "delete", code=2)


@pytest.mark.parametrize(
    "args",
    [("x", "!bad"), ("x", "show", "-s"), ("show", "show"), ("alias set", "show"), ("x", "x"), ("x", "show '")],
)
def test_alias_rejects_unsafe_or_invalid(run, args):
    run("alias", "set", *args, code=2)
    assert not run("alias", "list")


def test_import_validates_before_writing(run, tmp_path):
    file = tmp_path / "input.yml"
    file.write_text("a: show okay\nb: '!bad'\n")
    run("alias", "import", str(file), code=2)
    assert not run("alias", "list")
    run("alias", "import", "-", stdin="a: show okay\n")
    assert run("a") == "('okay',)"


@pytest.fixture
def executable(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX extensions")
    source = tmp_path / "gh-sample" / "gh-sample"
    source.parent.mkdir()
    source.write_text("#!/bin/sh\nexit 9\n")
    source.chmod(0o700)
    return source


def test_explicit_install_snapshot_and_forwarding(run, executable, monkeypatch, launch):
    monkeypatch.chdir(executable.parent)
    monkeypatch.setenv("PATH", str(executable.parent))
    monkeypatch.setenv("GC_TOKEN", "test-only")
    run("sample", code=2)
    run("extension", "exec", "sample", code=1)
    run("extension", "install", ".")
    run("extension", "install", ".", code=1)
    executable.write_text("#!/bin/sh\nexit 0\n")
    launch.side_effect = [9, 0, 0]
    run("sample", code=9)
    installed = Path(launch.call_args.args[0][0])
    assert installed.read_text() == "#!/bin/sh\nexit 9\n"
    assert run("extension", "ls") == "gh-sample"
    run("extension", "install", str(executable.parent), "--force")
    run("sample", "--help", "a b")
    run("extension", "exec", "sample", "--help", "a b")
    assert installed.read_text() == executable.read_text()
    for call in launch.call_args_list[1:]:
        assert call.args[0] == [str(installed), "--help", "a b"]
        assert "GC_TOKEN" not in call.kwargs["env"]
    run("extension", "uninstall", "sample")
    assert executable.exists()
    assert not run("extension", "list")


def test_extension_rejects_links_and_remote(run, executable, tmp_config_dir):
    for remote in ("user/gh-sample", "https://example.invalid/gh-sample"):
        run("extension", "install", remote, code=2)
    run("extension", "install", ".", "--pin", "v1", code=2)
    run("extension", "remove", "../sample", code=1)
    run("extension", "exec", str(executable), code=1)
    run("extension", "install", str(executable.parent))
    target = tmp_config_dir / "commands" / "gh-sample"
    target.unlink()
    target.symlink_to(executable)
    assert "unsafe" in run("sample", code=1)
    run("extension", "remove", "sample", code=1)
    executable.unlink()
    executable.symlink_to("/bin/sh")
    run("extension", "install", str(executable.parent), code=1)


def test_builtin_precedence(run, executable, tmp_path, launch):
    folder = tmp_path / "gh-show"
    folder.mkdir()
    executable.rename(folder / folder.name)
    run("extension", "install", str(folder))
    assert run("show", "original") == "('original',)"
    launch.side_effect = [9]
    run("extension", "exec", "show", code=9)


def test_unsafe_storage_cannot_dispatch(run, executable, tmp_config_dir):
    (tmp_config_dir / "commands").symlink_to(executable.parent)
    assert "unsafe" in run("sample", code=1)
    assert "unsafe" in run("alias", "set", "a", "show", code=1)
    assert not (executable.parent / "aliases.json").exists()


def test_co_cannot_be_shadowed(run, tmp_config_dir):
    from gitcode_cli.cli import main
    from gitcode_cli.helptext import GCSectionGroup

    assert type(alias_group) is type(extension_group) is GCSectionGroup
    assert main.commands["co"] is main.commands["pr"].commands["checkout"]
    run("alias", "set", "co", "show", code=2)
    folder = tmp_config_dir / "commands"
    folder.mkdir()
    (folder / "aliases.json").write_text('{"co":"alias list"}')
    (folder / "gh-co").write_text("#!/bin/sh\n")
    assert expand_root_args(click.Context(main), ["co", "42"]) == ["co", "42"]


def test_create_script(run, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    run("extension", "create", "../bad", code=2)
    run("extension", "create", "tool")
    path = tmp_path / "gh-tool" / "gh-tool"
    assert path.read_bytes().startswith(b"#!/bin/sh\n")
    path.write_text("keep")
    run("extension", "create", "gh-tool", code=1)
    assert path.read_text() == "keep"


def script(data=b"#!/bin/sh\nexit 1\n"):
    return {"path": "gh-tool", "type": "file", "encoding": "base64", "content": base64.b64encode(data).decode()}


def test_review_upgrade_and_remove(run, client, tmp_config_dir, launch):
    client.get.return_value = script()
    run("extension", "install", "https://gitcode.com/team/gh-tool", "--trust-source")
    client.get.assert_called_once_with("/repos/team/gh-tool/contents/gh-tool", params={})
    path = tmp_config_dir / "commands" / "review-tool" / "gh-tool"
    assert path.read_bytes() == b"#!/bin/sh\nexit 1\n"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert "team/gh-tool" in run("extension", "list")
    run("extension", "exec", "tool", code=1)
    run("tool", code=2)
    assert "up to date" in run("extension", "upgrade", "tool")
    client.get.return_value = script(b"#!/bin/sh\nexit 2\n")
    assert "update available" in run("extension", "upgrade", "--dry-run", "--all")
    assert path.read_bytes().endswith(b"exit 1\n")
    run("extension", "upgrade", "--all")
    assert path.read_bytes().endswith(b"exit 2\n")
    client.get.reset_mock()
    run("extension", "install", "other/gh-tool", "--trust-source", "--force", code=1)
    client.get.assert_not_called()
    run("extension", "upgrade", "--all", "tool", code=2)
    run("extension", "remove", "tool")
    assert not path.parent.exists()
    launch.assert_not_called()


def test_gitcode_pin_and_trust(run, client):
    for source in ["https://gitcode.com.evil.invalid/u/gh-tool", "u/../gh-tool", "u/gh-tool?ref=bad", "u/not-gh"]:
        run("extension", "install", source, "--trust-source", code=2)
    run("extension", "install", "u/gh-tool", "--trust-source", "--pin", "main", code=2)
    run("extension", "install", "u/gh-tool", code=2)
    client.get.assert_not_called()
    client.get.return_value = script()
    pin = "a" * 40
    run("extension", "install", "u/gh-tool", "--trust-source", "--pin", pin)
    assert pin in run("extension", "upgrade", "--all")
    assert client.get.call_count == 1
    run("extension", "upgrade", "tool", "--force")
    client.get.assert_called_with("/repos/u/gh-tool/contents/gh-tool", params={"ref": pin})


@pytest.mark.parametrize(
    "item",
    [
        script(b"#!/bin/sh\n\x00"),
        script(b"\xff"),
        script(b"\x7fELF"),
        script(b"#!/bin/sh\n" + b"a" * 1048576),
        dict(script(), type="symlink"),
        dict(script(), truncated=True),
        dict(script(), path="other"),
        dict(script(), size=1),
        dict(script(), content="!!"),
    ],
)
def test_remote_rejects_unreviewable_files(run, client, item, tmp_config_dir):
    client.get.return_value = item
    run("extension", "install", "u/gh-tool", "--trust-source", code=1)
    assert not (tmp_config_dir / "commands").exists()


def test_search_browse(run, client, tmp_config_dir, monkeypatch):
    client.get.return_value = [
        {"id": 1, "full_name": "a/other"},
        {"id": 2, "full_name": "b/gh-fork"},
        {"id": 3, "full_name": "a/gh-tool", "license": "MIT", "description": "nice\x1b[0m"},
    ]
    output = run(
        "extension", "search", "tool", "--owner", "a", "--license", "mit", "-L", "1", "--json", "fullName,license"
    )
    assert json.loads(output) == [{"fullName": "a/gh-tool", "license": "MIT"}]
    assert client.get.call_args.kwargs["params"]["q"] == "tool"
    assert client.get.call_args.kwargs["params"]["sort"] == "stars_count"
    output = run("extension", "browse", "-s", "--debug")
    assert "a/gh-tool\nnice" in output and "\x1b" not in output and "a/other" not in output
    assert not (tmp_config_dir / "commands").exists()
    browser = Mock()
    monkeypatch.setattr("gitcode_cli.commands.extension.open_in_browser", browser)
    run("extension", "search", "a&b", "--web")
    browser.assert_called_once_with("https://gitcode.com/search?q=a%26b")
