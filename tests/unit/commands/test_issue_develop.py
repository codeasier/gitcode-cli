"""Offline checks for issue branches, local filtering and private recovery files."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
from click.testing import CliRunner

from gitcode_cli import pr_git
from gitcode_cli.cli import main
from gitcode_cli.errors import APIError, NetworkError

SHA = "a" * 40
BASE = {"name": "main", "commit": {"id": SHA}}
BRANCH = {"name": "issue-7", "commit": {"sha": SHA}}


@pytest.fixture
def client(monkeypatch, tmp_config_dir):
    fake = MagicMock()
    fake.get.side_effect = [{"number": "7"}, BASE, ["keep"], ["keep"], ["keep", "issue-7"]]
    fake.post.return_value = BRANCH
    fake.put.return_value = ["keep", "issue-7"]
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda self: fake)
    return fake


def invoke(*args, answer="", repo="o/r"):
    return CliRunner().invoke(main, ["--token", "synthetic-secret", "issue", "-R", repo, *args], input=answer)


def test_create_from_selected_repo_default_and_no_implicit_link(client):
    client.get.side_effect = [{"number": 7}, {"default_branch": "main"}, BASE]
    client.post.return_value = {**BRANCH, "name": "fix/7"}
    result = invoke("develop", "7", "--branch-repo", "o/fork", "--name", "fix/7")
    assert result.exit_code == 0, result.output
    assert "o/fork:fix/7" in result.output and "No native issue link" in result.output
    assert client.mock_calls == [
        call.get("/repos/o/r/issues/7"),
        call.get("/repos/o/fork"),
        call.get("/repos/o/fork/branches/main"),
        call.post("/repos/o/fork/branches", json={"branch_name": "fix/7", "refs": "main"}),
    ]


def test_same_repo_links_preserve_existing_and_verify(client):
    result = invoke("develop", "7", "-b", "main")
    assert result.exit_code == 0 and "Verified link" in result.output
    endpoint = "/repos/o/r/issues/7/related_branches"
    assert client.mock_calls[2:] == [
        call.get(endpoint),
        call.post("/repos/o/r/branches", json={"branch_name": "issue-7", "refs": "main"}),
        call.get(endpoint),
        call.put(endpoint, json={"branch_names": ["keep", "issue-7"]}),
        call.get(endpoint),
    ]


@pytest.mark.parametrize(
    "before,second,after,writes",
    [
        (["keep"], ["keep", "raced"], None, 0),
        (["keep"], ["keep"], ["issue-7"], 1),
        (["keep"], ["keep"], APIError("readback failed"), 1),
        (["keep"], ["keep"], ["keep", "issue-7", "later"], 1),
    ],
)
def test_link_races_never_retry_or_checkout(client, git, before, second, after, writes):
    client.get.side_effect = [{"number": 7}, BASE, before, second, after]
    result = invoke("develop", "7", "-b", "main", "-c")
    assert result.exit_code == 1 and "links unconfirmed" in result.output
    client.post.assert_called_once()
    assert client.put.call_count == writes
    client.delete.assert_not_called()
    git[0].fetch.assert_not_called()


def test_link_api_failure_reports_partial_success(client):
    client.put.side_effect = APIError("rejected")
    result = invoke("develop", "7", "-b", "main")
    assert result.exit_code == 1 and "Created o/r:issue-7 remotely" in result.output
    client.put.assert_called_once()


def test_already_linked_requires_no_replacement(client):
    client.get.side_effect = [{"number": 7}, BASE, ["issue-7"], ["issue-7"]]
    assert invoke("develop", "7", "-b", "main").exit_code == 0
    client.put.assert_not_called()


def test_unverified_initial_links_stop_branch_creation(client):
    client.get.side_effect = [{"number": 7}, BASE, ["a", "a"]]
    assert invoke("develop", "7", "-b", "main").exit_code == 1
    client.post.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["--list", "-c"],
        ["-c", "--worktree", "new"],
        ["--branch-repo", ""],
        ["--branch-repo", "other.invalid/o/r"],
        ["--name", "-x"],
        ["--base", "HEAD"],
        ["--base", "refs/heads/main"],
        ["--base", "a..b"],
        ["--base", "issue-7"],
    ],
)
def test_invalid_develop_never_posts(client, args):
    result = invoke("develop", "7", *args)
    assert result.exit_code in (1, 2) and ("Error" in result.output or "error:" in result.output)
    client.post.assert_not_called()


@pytest.mark.parametrize(
    "row",
    [
        None,
        {"name": "main"},
        {"name": "main", "commit": {"sha": "bad"}},
        {"name": "main", "commit": {"sha": SHA, "id": "b" * 40}},
    ],
)
def test_invalid_base_evidence(client, row):
    client.get.side_effect = [{"number": 7}, row]
    result = invoke("develop", "7", "-b", "main")
    assert result.exit_code == 1 and "error:" in result.output
    client.post.assert_not_called()


@pytest.mark.parametrize("response", [None, {**BRANCH, "commit": {"sha": "b" * 40}}, APIError("conflict")])
def test_ambiguous_create_not_repeated(client, response):
    client.post.side_effect = [response]
    result = invoke("develop", "7", "-b", "main")
    assert result.exit_code == 1 and "Inspect the remote" in result.output
    client.post.assert_called_once()
    client.delete.assert_not_called()


@pytest.fixture
def git(monkeypatch):
    responses = {"rev-parse": "true", "status": "", "show-ref": "", "FETCH_HEAD^{commit}": SHA, "HEAD": SHA}

    def run(*args, **kwargs):
        return SimpleNamespace(
            stdout=responses.get(args[-1], responses.get(args[0], "")),
            returncode=responses.get("exists", 1) if args[0] == "show-ref" else 0,
        )

    mock = MagicMock()
    mock.run.side_effect = run
    mock.matches.return_value = True
    monkeypatch.setattr(pr_git, "_git", mock.run)
    monkeypatch.setattr(pr_git, "_remote_matches", mock.matches)
    monkeypatch.setattr(pr_git, "_git_source", mock.fetch)
    return mock, responses


@pytest.mark.parametrize("worktree", [True, False])
def test_verified_checkout(client, git, tmp_path, worktree):
    mock, _ = git
    path = str(tmp_path / "other")
    args = ["--worktree", path] if worktree else ["--checkout"]
    result = invoke("develop", "7", "-b", "main", *args)
    assert result.exit_code == 0, result.output
    client.post.assert_called_once_with("/repos/o/r/branches", json={"branch_name": "issue-7", "refs": "main"})
    source = pr_git.PRHead("https://gitcode.com/o/r.git", "issue-7", SHA)
    mock.matches.assert_called_once_with(source, "origin")
    mock.fetch.assert_called_once_with(source, "fetch", "refs/heads/issue-7", "--no-tags", "--no-recurse-submodules")
    if worktree:
        mock.run.assert_any_call("worktree", "add", "-b", "issue-7", "--", path, SHA)
    else:
        mock.run.assert_any_call("checkout", "-b", "issue-7", SHA, "--")


@pytest.mark.parametrize("failure", ["status", "rev-parse", "exists", "origin", "path"])
def test_preflight_before_remote_write(client, git, failure, tmp_path):
    mock, responses = git
    responses[failure] = 0 if failure == "exists" else "unexpected"
    mock.matches.return_value = failure != "origin"
    args = ["--worktree", str(tmp_path)] if failure == "path" else ["-c"]
    result = invoke("develop", "7", "-b", "main", *args)
    assert result.exit_code in (1, 2) and result.output
    client.post.assert_not_called()
    mock.fetch.assert_not_called()


@pytest.mark.parametrize("key", ["FETCH_HEAD^{commit}", "HEAD"])
def test_local_failure_does_not_undo_remote_creation(client, git, key):
    mock, responses = git
    responses[key] = "b" * 40
    result = invoke("develop", "7", "-b", "main", "-c")
    assert result.exit_code == 1 and "local checkout failed" in result.output
    client.post.assert_called_once()
    client.delete.assert_not_called()
    if key != "HEAD":
        assert not any(c.args[0] == "checkout" for c in mock.run.call_args_list)


def test_local_mention_boundaries_and_pagination(client):
    client.get.side_effect = [
        {"login": "a.b"},
        [{"title": "email@a.b @a.b.more"}, {"body": "@a.b-foo @a.bfoo @axb"}],
        [{"description": "ping @A.B.", "number": 2}, {"title": "(@a.b)", "number": 3}],
    ]
    result = invoke("list", "--mention", "@me", "-A", "@me", "-L", "2", "--json", "number")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == [{"number": 2}, {"number": 3}]
    assert client.get.call_count == 3
    assert client.get.call_args.kwargs["params"]["creator"] == "a.b"
    assert client.get.call_args.kwargs["params"]["mention"] is None


def test_auto_draft_is_bound_to_repository_and_recoverable(client, tmp_config_dir):
    client.post.side_effect = [NetworkError("timeout"), {"html_url": "https://gitcode.com/o/r/issues/8"}]
    result = invoke("create", "-t", "Draft", "-b", "private body", "--type", "Task", "-a", "alice", "-m", "7")
    assert result.exit_code == 1 and "timeout" in result.output and "--recover" in result.output
    assert "private body" not in result.output
    (path,) = (tmp_config_dir / "issue-drafts").glob("*.json")
    assert "synthetic-secret" not in path.read_text()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
    args = ("create", "--recover", str(path))
    assert invoke(*args, answer="y\n", repo="o/other").exit_code == 1
    assert invoke(*args, answer="y\n").exit_code == 0
    assert client.post.call_args_list[0] == client.post.call_args_list[1]
    assert len(client.post.call_args_list) == 2


def test_draft_does_not_save_credentials(client, tmp_config_dir):
    client.post.side_effect = APIError("failure")
    result = invoke("create", "-t", "Draft", "-b", "synthetic-secret")
    assert result.exit_code == 1 and "Draft not saved" in result.output
    assert "synthetic-secret" not in result.output and not (tmp_config_dir / "issue-drafts").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission and symlink policy")
@pytest.mark.parametrize("mode", ["link", "public", "io"])
def test_draft_storage_failure_preserves_original_error(client, tmp_config_dir, monkeypatch, mode):
    client.post.side_effect = APIError("original")
    directory = tmp_config_dir / "issue-drafts"
    if mode == "link":
        directory.symlink_to(tmp_config_dir)
    elif mode == "public":
        directory.mkdir()
        directory.chmod(0o755)
    else:
        monkeypatch.setattr(os, "fsync", MagicMock(side_effect=OSError("not writable")))
    result = invoke("create", "-t", "Draft", "-b", "hidden text")
    assert result.exit_code == 1 and "original" in result.output and "Unable to securely save" in result.output
    assert "hidden text" not in result.output and not list(directory.glob("issue-*.json"))
