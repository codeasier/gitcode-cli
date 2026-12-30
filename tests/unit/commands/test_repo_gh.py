"""Offline repository workflows corresponding to the gh 2.108.0 manual."""

from __future__ import annotations

import base64
import json
import subprocess
from unittest.mock import MagicMock, call

import pytest
from click.testing import CliRunner

from gitcode_cli import repo_git
from gitcode_cli.cli import main
from gitcode_cli.commands import repo


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GC_TOKEN", "synthetic-repo-token")
    client = MagicMock()
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda _: client)
    return client


def run(*args, stdin=None):
    return CliRunner().invoke(main, ["repo", *args], input=stdin, catch_exceptions=False)


@pytest.mark.parametrize("action,status", [("archive", 2), ("unarchive", 0)])
def test_archive_verifies_status(api, action, status):
    assert run(action, "team/r", stdin="n\n").exit_code == 1
    api.put.assert_not_called()
    api.put.return_value = {"code": 1}
    api.get.return_value = {"full_name": "team/r", "status": status}
    assert run(action, "team/r", "-y").exit_code == 0
    api.put.assert_called_once_with("/org/team/repo/r/status", json={"status": status})
    api.get.return_value = {"full_name": "different/r", "status": status}
    assert run(action, "team/r", "--yes").exit_code == 1
    api.put.return_value = {"code": 0}
    assert run(action, "team/r", "--yes").exit_code == 1
    assert api.get.call_count == 2


@pytest.mark.parametrize("bare", [False, True])
def test_source_remote_and_push(api, tmp_path, monkeypatch, bare):
    directory = tmp_path / ("local.git" if bare else "local")
    subprocess.run(["git", "init", *(["--bare"] if bare else []), str(directory)], check=True)
    if not bare:
        repo_git.git(
            directory,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "fixture",
        )
    api.get.return_value = {"login": "person"}
    api.post.return_value = {
        "full_name": "person/local",
        "private": True,
        "http_url_to_repo": "https://other.invalid/secret",
    }
    real_git = repo_git.git
    pushes = []

    def record(cwd, *args):
        if args[0] == "push":
            pushes.append(args)
            return ""
        return real_git(cwd, *args)

    monkeypatch.setattr(repo_git, "git", record)
    result = run("new", "--source", str(directory), "-r", "publish", "--push")
    assert result.exit_code == 0, result.output
    assert "secret" not in result.output
    assert pushes == [("push", "--mirror", "publish") if bare else ("push", "--set-upstream", "publish", "HEAD")]
    assert real_git(directory, "remote", "get-url", "publish") == "https://gitcode.com/person/local.git"
    assert run("create", "-s", str(directory), "-r", "publish").exit_code == 2
    api.post.assert_called_once_with("/user/repos", json={"name": "local", "private": True})


@pytest.mark.parametrize(
    "item", [{"full_name": "other/local", "private": True}, {"full_name": "person/local", "private": False}]
)
def test_source_destination_must_be_confirmed(api, item, monkeypatch):
    api.get.return_value = {"login": "person"}
    api.post.return_value = item
    monkeypatch.setattr(repo_git, "prepare_source", lambda *_: False)
    attach = MagicMock()
    monkeypatch.setattr(repo_git, "attach_source", attach)
    assert run("create", "local", "-s", ".", "--push").exit_code == 1
    attach.assert_not_called()


def test_push_refuses_rewritten_url(api, monkeypatch, tmp_path):
    git = MagicMock(side_effect=["", "https://other.invalid/sensitive"])
    monkeypatch.setattr(repo_git, "git", git)
    monkeypatch.setattr(repo_git, "prepare_source", lambda *_: False)
    api.post.return_value = {"full_name": "team/r", "private": True}
    result = run("create", "team/r", "--source", ".", "--push")
    assert result.exit_code == 1 and "sensitive" not in result.output
    assert git.call_args_list == [
        call(tmp_path, "remote", "add", "origin", "https://gitcode.com/team/r.git"),
        call(tmp_path, "remote", "get-url", "--push", "--all", "origin"),
    ]


@pytest.mark.parametrize(
    "flags",
    [
        ["--remote", "x"],
        ["--push"],
        ["-s", ".", "--clone"],
        ["--source", ".", "--add-readme"],
        ["-s", ".", "--remote", "-bad"],
        ["--hash-algorithm", "sha256"],
        ["-p", "github.com/x/y"],
    ],
)
def test_bad_create_flags_fail_before_mutation(api, flags):
    assert run("create", "r", *flags).exit_code != 0
    api.post.assert_not_called()


def test_create_template_homepage(api):
    api.post.return_value = {"full_name": "person/r"}
    result = run("create", "r", "-p", "team/template", "-h", "https://example.org", "--hash-algorithm", "sha1")
    assert result.exit_code == 0, result.output
    api.post.assert_called_once_with(
        "/user/repos",
        json={
            "name": "r",
            "private": True,
            "project_template": "team/template",
            "homepage": "https://example.org",
        },
    )


def test_clone_bare_name_only_looks_up_login_and_respects_git_separator(api, monkeypatch, tmp_path):
    api.get.return_value = {"login": "person"}
    clone = MagicMock()
    monkeypatch.setattr(repo, "_git_clone", clone)
    result = run("clone", "fork", str(tmp_path), "--", "-u", "git-upload-pack")
    assert result.exit_code == 0, result.output
    clone.assert_called_once_with("https://gitcode.com/person/fork.git", str(tmp_path), "-u", "git-upload-pack")
    api.get.assert_called_once_with("/user")


@pytest.mark.parametrize("flags", [(), ("--no-upstream",), ("-u", "git-upload-pack")])
def test_authenticated_clone_skips_parent_lookup(api, monkeypatch, flags):
    monkeypatch.setattr(repo, "_git_clone", MagicMock())
    assert run("clone", "team/r", *flags).exit_code == 0
    native = () if "--no-upstream" in flags else flags
    repo._git_clone.assert_called_once_with("https://gitcode.com/team/r.git", *native)
    api.get.assert_not_called()


def test_fork_remote_renames_matching_origin_only(api, tmp_path):
    subprocess.run(["git", "init", str(tmp_path)], check=True)
    repo_git.git(tmp_path, "remote", "add", "origin", "https://gitcode.com/team/r.git")
    api.post.return_value = {"full_name": "person/fork"}
    assert run("fork", "other/r", "--remote").exit_code == 2
    api.post.assert_not_called()
    result = run("fork", "--remote", "--clone=false", "--fork-name", "fork")
    assert result.exit_code == 0, result.output
    assert repo_git.git(tmp_path, "remote", "get-url", "origin") == "https://gitcode.com/person/fork.git"
    assert repo_git.git(tmp_path, "remote", "get-url", "upstream") == "https://gitcode.com/team/r.git"


def test_fork_remote_rolls_back_rename(api, monkeypatch):
    import click

    git = MagicMock(side_effect=[None, click.ClickException("failed"), None])
    monkeypatch.setattr(repo_git, "git", git)
    with pytest.raises(click.ClickException):
        repo_git.attach_fork("origin", "https://gitcode.com/person/r.git", True)
    assert git.call_args.args[1:] == ("remote", "rename", "upstream", "origin")


def test_edit_topics_modules_and_pull_settings(api):
    api.get.return_value = {"full_name": "o/r", "name": "Project", "project_labels": [{"name": "Keep"}, "old"]}
    api.put.side_effect = [
        {"code": 1},
        {"disable_fork": True},
        {"merge_request_setting": {"delete_source_branch_when_merged": 1, "disable_squash_merge": False}},
    ]
    result = run(
        "edit",
        "o/r",
        "--add-topic",
        "A,B",
        "--remove-topic",
        "Old",
        "--allow-forking=false",
        "--enable-discussions",
        "--enable-issues=false",
        "--delete-branch-on-merge",
        "--enable-squash-merge",
    )
    assert result.exit_code == 0, result.output
    api.patch.assert_called_once_with("/repos/o/r", json={"name": "Project", "tags": ["Keep", "a", "b"]})
    assert api.put.call_args_list == [
        call("/repos/o/r/module/setting", json={"has_issue": False, "has_discussion": True}),
        call("/repos/o/r/repo_settings", json={"disable_fork": True}),
        call(
            "/repos/o/r/pull_request_settings",
            json={"delete_source_branch_when_merged": True, "disable_squash_merge": False},
        ),
    ]


def test_edit_requires_consent_and_known_labels(api):
    assert run("edit", "o/r", "--visibility", "public").exit_code == 2
    api.get.return_value = {"full_name": "o/r", "name": "r", "project_labels": [{}]}
    assert run("edit", "o/r", "--add-topic", "a").exit_code == 1
    api.patch.assert_not_called()


def test_list_and_view_projection(api):
    api.get.return_value = [
        {"name": "match", "project_labels": ["A", "b"], "default_branch": "main"},
        {"name": "other", "project_labels": ["b"]},
    ]
    result = run("ls", "--topic", "a,b", "--json", "name,defaultBranchRef,repositoryTopics")
    assert json.loads(result.output) == [
        {"name": "match", "defaultBranchRef": {"name": "main"}, "repositoryTopics": [{"name": "A"}, {"name": "b"}]}
    ]
    api.get.side_effect = [{"name": "r"}, {"content": base64.b64encode(b"test branch").decode()}]
    result = run("view", "o/r", "-b", "feature/a")
    assert result.exit_code == 0 and "test branch" in result.output
    assert api.get.call_args.kwargs["params"] == {"ref": "feature/a"}


def test_sync_source_is_checked_before_put(api):
    api.get.return_value = {"fork": True, "parentfull_name": "team/r"}
    assert run("sync", "o/r", "-s", "other/r", "-b", "main").exit_code == 1
    api.put.assert_not_called()
    api.put.return_value = {"repo_sync_result": True}
    assert run("sync", "o/r", "--source", "team/r", "-b", "main").exit_code == 0
    api.put.assert_called_once_with("/repos/o/r/sync_repo", json={"branch": "main"})


def test_verified_file_formats_and_raw_opt_in(api, monkeypatch):
    monkeypatch.setattr(repo, "fetch_file", lambda *_: b"\x1b[31mexample")
    args = ("read-file", "-R", "team/r", "file")
    assert run(*args).exit_code == 1
    assert run(*args, "--allow-escape-sequences").stdout_bytes == b"\x1b[31mexample"
    assert run(*args, "--json", "path", "-t", "{{.path}}").output == "file"


def test_directory_default_branch_and_format(api, monkeypatch):
    detail = MagicMock(return_value={"default_branch": "trunk"})
    page = MagicMock(return_value=[])
    monkeypatch.setattr(repo, "bounded_json", detail)
    monkeypatch.setattr(repo, "fetch_page", page)
    result = run("read-dir", "-R", "team/r", "--json", "name", "-t", "{{range .}}{{.name}}{{end}}")
    assert result.exit_code == 0, result.output
    assert detail.call_args.args[1] == "/repos/team/r"
    assert page.call_args.args[3] == "trunk"


@pytest.mark.parametrize(
    "group,key,text",
    [
        ("license", "MIT", "Permission is hereby granted"),
        ("license", "ISC", "ISC License"),
        ("gitignore", "Python", "__pycache__"),
    ],
)
def test_offline_catalogs(api, group, key, text):
    assert key in run(group, "ls").output
    assert text in run(group, "view", key).output
    assert run(group, "view", "unknown").exit_code == 2
    api.get.assert_not_called()
