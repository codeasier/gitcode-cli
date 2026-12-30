"""Real Git transactions, using only local disposable repositories and fake API responses."""

from __future__ import annotations

import copy
import os
import subprocess
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from gitcode_cli import pr_branch as pb
from gitcode_cli.cli import main
from gitcode_cli.errors import GCError


@pytest.fixture
def remote(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("GIT_") or key == "SSH_AUTH_SOCK":
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GC_TOKEN", "synthetic-token")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".gitconfig").write_text("[user]\n name = Tester\n email = test@example.invalid\n")
    seed = tmp_path / "seed"
    seed.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=seed, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "--template=", "-b", "main")
    (seed / "base").write_text("initial\n")
    git("add", "base")
    git("commit", "-m", "initial")
    git("checkout", "-b", "feature")
    (seed / "feature").write_text("feature\n")
    git("add", "feature")
    git("commit", "-m", "feature")
    git("checkout", "main")
    (seed / "base").write_text("advanced\n")
    git("commit", "-am", "base change")
    init = pb._Git.__init__
    directories = []

    def local(self, path, url):
        assert url == "git@gitcode.com:o/r.git"
        directories.append(path)
        init(self, path, seed.as_uri())
        assert self.env["GIT_ALLOW_PROTOCOL"] == "ssh"
        assert "synthetic-token" not in str(self.env)
        assert "GIT_CONFIG_COUNT" not in self.env
        self.env["GIT_ALLOW_PROTOCOL"] = "file"

    monkeypatch.setattr(pb._Git, "__init__", local)
    client = Mock()
    client.post.return_value = {"number": 12}
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda _: client)
    changes = {}

    def detail(_resource, path, _params, _token, _parts):
        number = int(path.rsplit("/", 1)[1])
        assert path == f"/repos/o/r/pulls/{number}"
        name = "feature" if number == 7 else client.post.call_args.kwargs["json"]["head"]

        def side(ref):
            return {"ref": ref, "sha": git("rev-parse", ref), "repo": {"full_name": "o/r", "id": 77}}

        item = {"id": number + 100, "number": number, "state": "open", "head": side(name), "base": side("main")}
        if number == 7:
            item.update(changes)
        return item

    monkeypatch.setattr(pb, "bounded_json", detail)
    yield git, changes, client, seed
    assert all(not path.exists() for path in directories)


def invoke(*args):
    return CliRunner().invoke(main, ["pr", *args, "-R", "o/r"], catch_exceptions=False)


def test_update_merge_preserves_both_parents_and_environment(remote, monkeypatch):
    git, _, client, seed = remote
    old, base = git("rev-parse", "feature"), git("rev-parse", "main")
    (seed / "dirty").write_text("untouched")
    with monkeypatch.context() as isolated:
        # Hostile inherited Git environment must not change the temporary repository.
        isolated.setenv("GIT_CONFIG_COUNT", "1")
        isolated.setenv("GIT_CONFIG_KEY_0", "url.file:///no-such-repo.insteadOf")
        isolated.setenv("GIT_CONFIG_VALUE_0", "file:///unrelated")
        result = invoke("update-branch", "7")
    assert result.exit_code == 0, result.output
    assert git("show", "-s", "--format=%P", "feature") == f"{old} {base}"
    assert git("rev-parse", "main") == base
    assert (seed / "dirty").read_text() == "untouched"
    assert not client.mock_calls
    current = git("rev-parse", "feature")
    again = invoke("update-branch", "7")
    assert again.exit_code == 0 and "already includes" in again.output
    assert git("rev-parse", "feature") == current


def test_fast_forward(remote):
    git, _, _, _ = remote
    git("branch", "-f", "feature", "main^")
    result = invoke("update-branch", "7")
    assert result.exit_code == 0, result.output
    assert git("rev-parse", "feature") == git("rev-parse", "main")


def test_update_conflict_never_pushes(remote):
    git, _, _, seed = remote
    (seed / "feature").write_text("conflict\n")
    git("add", "feature")
    git("commit", "-m", "conflict")
    old = git("rev-parse", "feature")
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "merge-tree" in result.output
    assert git("rev-parse", "feature") == old


def test_disabled_guard_prevents_push(remote, monkeypatch):
    git, _, _, _ = remote
    old = git("rev-parse", "feature")
    access = os.access
    monkeypatch.setattr(os, "access", lambda path, mode: not str(path).endswith("pre-push") and access(path, mode))
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "not confirmed" in result.output
    assert git("rev-parse", "feature") == old


def test_changed_fetch_oid_prevents_push(remote, monkeypatch):
    git, _, _, _ = remote
    old = git("rev-parse", "feature")
    run = pb._Git.run

    def changed(self, *args, **kwargs):
        if args == ("rev-parse", "--verify", "refs/gc/head^{commit}"):
            return "c" * 40
        return run(self, *args, **kwargs)

    monkeypatch.setattr(pb._Git, "run", changed)
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "Fetched commit" in result.output
    assert git("rev-parse", "feature") == old


def test_update_requires_api_authentication(remote, monkeypatch):
    monkeypatch.delenv("GC_TOKEN")
    monkeypatch.setattr(pb, "bounded_json", lambda *_: pytest.fail("unexpected API read"))
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "authentication" in result.output


def test_invalid_author_prevents_commit(remote, monkeypatch):
    git, _, _, _ = remote
    old = git("rev-parse", "feature")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "incorrect\nname")
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "author" in result.output
    assert git("rev-parse", "feature") == old


def test_receive_advertisement_guard_rejects_ancestor_reset(remote, monkeypatch):
    git, _, client, _ = remote
    push = pb._Git.push
    reset = git("rev-parse", "feature^")

    def race(self, ref, old, new):
        git("branch", "-f", "feature", reset)
        push(self, ref, old, new)

    monkeypatch.setattr(pb._Git, "push", race)
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "Push not confirmed" in result.output
    assert git("rev-parse", "feature") == reset
    assert not client.mock_calls


@pytest.mark.parametrize("change", ["state", "id", "fork", "same", "number", "repo", "sha", "url", "default"])
def test_snapshot_mismatch_fails_closed(remote, change):
    git, changes, client, _ = remote
    old = git("rev-parse", "feature")
    head = {"ref": "feature", "sha": old, "repo": {"full_name": "o/r", "id": 77}}
    if change == "default":
        git("checkout", "feature")
    elif change == "fork":
        head["repo"]["full_name"] = "other/r"
    elif change == "same":
        head["ref"] = "MAIN"
    elif change == "repo":
        head["repo"]["id"] = 78
    elif change == "sha":
        head["sha"] = "f" * 40
    else:
        changes[change] = "invalid"
    changes["head"] = head
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "synthetic-token" not in result.output
    assert git("rev-parse", "feature") == old
    assert not client.mock_calls


def test_second_snapshot_changed(remote, monkeypatch):
    git, _, _, _ = remote
    old = git("rev-parse", "feature")
    detail = pb.bounded_json
    calls = []

    def changed(*args):
        row = detail(*args)
        row["id"] += len(calls)
        calls.append(1)
        return row

    monkeypatch.setattr(pb, "bounded_json", changed)
    result = invoke("update-branch", "7")
    assert result.exit_code == 1 and "changed before push" in result.output
    assert git("rev-parse", "feature") == old


def merged(remote):
    git, changes, _, seed = remote
    git("merge", "--no-ff", "-m", "original", "feature")
    oid = git("rev-parse", "HEAD")
    changes["state"] = "merged"
    (seed / "later").write_text("after\n")
    git("add", "later")
    git("commit", "-m", "later")
    return oid


def test_revert_creates_verified_inverse_and_preserves_later_changes(remote):
    git, _, client, _ = remote
    merge = merged(remote)
    base = git("rev-parse", "main")
    result = invoke("revert", "7", "--merge-commit", merge, "-t", "Undo", "-b", "details", "-d")
    assert result.exit_code == 0 and "#12" in result.output, result.output
    client.post.assert_called_once()
    data = client.post.call_args.kwargs["json"]
    assert data["title"] == "Undo" and data["body"] == "details" and data["draft"]
    branch = data["head"]
    assert branch.startswith("revert-7-") and data["base"] == "main"
    assert git("rev-parse", f"{branch}^") == base == git("rev-parse", "main")
    assert git("ls-tree", "--name-only", branch).splitlines() == ["base", "later"]


@pytest.mark.parametrize("failure", ["api", "number", "readback"])
def test_revert_partial_success_keeps_branch_and_never_retries(remote, failure, monkeypatch):
    git, _, client, _ = remote
    merge = merged(remote)
    if failure == "api":
        client.post.side_effect = GCError("synthetic-token")
    elif failure == "number":
        client.post.return_value = {"number": True}
    else:
        detail = pb.bounded_json

        def wrong(*args):
            row = copy.deepcopy(detail(*args))
            if row["number"] == 12:
                row["head"]["sha"] = "e" * 40
            return row

        monkeypatch.setattr(pb, "bounded_json", wrong)
    result = invoke("revert", "7", "--merge-commit", merge)
    assert result.exit_code == 1 and "revert PR not confirmed" in result.output, result.output
    client.post.assert_called_once()
    branch = client.post.call_args.kwargs["json"]["head"]
    assert branch in result.output and "synthetic-token" not in result.output
    assert git("rev-parse", branch)


def test_revert_wrong_merge_does_not_publish(remote):
    git, _, client, _ = remote
    merged(remote)
    result = invoke("revert", "7", "--merge-commit", git("rev-parse", "main"))
    assert result.exit_code == 1 and "two-parent" in result.output
    assert not git("branch", "--list", "revert-*")
    assert not client.mock_calls


@pytest.mark.parametrize(
    "args",
    [
        ["pr", "update-branch", "7"],
        ["pr", "update-branch", "7", "-R", "github.com/o/r"],
        ["pr", "update-branch", "7", "-R", "o/r.git"],
        ["-R", "different/r", "pr", "update-branch", "7", "-R", "o/r"],
        ["pr", "revert", "7", "-R", "o/r", "--merge-commit", "short"],
        ["pr", "revert", "7", "-R", "o/r", "--merge-commit", "a" * 40, "--title", " "],
    ],
)
def test_invalid_input_never_contacts_remote(monkeypatch, args):
    monkeypatch.setenv("GC_TOKEN", "fake")
    monkeypatch.setattr(pb, "bounded_json", lambda *_: pytest.fail("unexpected API read"))
    result = CliRunner().invoke(main, args, catch_exceptions=False)
    assert result.exit_code != 0
