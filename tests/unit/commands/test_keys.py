from __future__ import annotations

import base64
import sys
from unittest.mock import MagicMock, call

import pytest

from gitcode_cli.commands.keys import ssh_key_group
from gitcode_cli.errors import GCError

KEY = "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"x" * 32).decode()


@pytest.fixture
def account(mock_context, mock_app_context, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(mock_context, "client", lambda: client)
    return client


@pytest.mark.parametrize("command", ["list", "ls"])
def test_list(cli_runner, mock_context, account, command):
    rows = [{"id": i, "title": "work\r\n", "key": KEY, "created_at": "today"} for i in range(1, 102)]
    account.get.side_effect = [rows[:100], rows[100:]]
    result = cli_runner.invoke(ssh_key_group, [command], obj=mock_context)
    assert result.exit_code == 0
    assert result.output.splitlines() == [f"work\t{KEY}\t{i}\ttoday" for i in range(1, 102)]
    assert account.get.call_args_list == [call("/user/keys", params={"page": p, "per_page": 100}) for p in (1, 2)]


@pytest.mark.parametrize("rows", [{}, [None], [{"id": 1}], [{"id": 1, "title": "", "key": KEY}] * 2])
def test_bad_response(cli_runner, mock_context, account, rows):
    account.get.return_value = rows
    result = cli_runner.invoke(ssh_key_group, ["list"], obj=mock_context)
    assert isinstance(result.exception, GCError)


@pytest.mark.parametrize(("args", "comment", "title"), [([], " laptop", "laptop"), (["-"], "", "SSH key")])
def test_stdin(cli_runner, mock_context, account, args, comment, title):
    result = cli_runner.invoke(ssh_key_group, ["add", *args], obj=mock_context, input=KEY + comment + "\n")
    assert result.exit_code == 0
    assert KEY not in result.output
    account.post.assert_called_once_with("/user/keys", json={"title": title, "key": KEY + comment})


def test_file(cli_runner, mock_context, account, tmp_path):
    path = tmp_path / "synthetic.pub"
    path.write_text(KEY, encoding="utf-8")
    args = ["add", str(path), "-t", "work", "--type", "authentication"]
    result = cli_runner.invoke(ssh_key_group, args, obj=mock_context)
    assert result.exit_code == 0
    account.post.assert_called_once_with("/user/keys", json={"title": "work", "key": KEY})


@pytest.mark.parametrize(
    "data",
    ["", "-----BEGIN OPENSSH PRIVATE KEY-----", "ssh-ed25519 !!!", "ssh-rsa AAAA", KEY + "\n" + KEY, b"\xff"],
)
def test_invalid_key(cli_runner, mock_context, account, data):
    result = cli_runner.invoke(ssh_key_group, ["add"], obj=mock_context, input=data)
    assert isinstance(result.exception, GCError)
    assert not account.mock_calls


@pytest.mark.parametrize(
    "args",
    [["add", "--type", "signing"], ["add", "-t", " "], ["delete", "1"], ["delete", "-y", "0"], ["delete", "-y", "1/2"]],
)
def test_guard(cli_runner, mock_context, account, args):
    result = cli_runner.invoke(ssh_key_group, args, obj=mock_context, input="yes\n")
    assert result.exit_code == 2
    assert not account.mock_calls


def test_delete(cli_runner, mock_context, account):
    result = cli_runner.invoke(ssh_key_group, ["delete", "12", "-y"], obj=mock_context)
    assert result.exit_code == 0
    account.delete.assert_called_once_with("/user/keys/12")


@pytest.mark.parametrize("answer", ["y", "n"])
def test_confirm(cli_runner, mock_context, account, answer):
    with cli_runner.isolation(input=answer + "\n"):
        sys.stdin.isatty = lambda: True
        if answer == "y":
            ssh_key_group.main(["delete", "12"], obj=mock_context, standalone_mode=False)
            account.delete.assert_called_once_with("/user/keys/12")
        else:
            import click

            with pytest.raises(click.Abort):
                ssh_key_group.main(["delete", "12"], obj=mock_context, standalone_mode=False)
            account.delete.assert_not_called()
