"""Exercise PR JSON, uploads and board sequencing without a real repository or API."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, call

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.errors import APIError

CREATE = ["create", "-B", "main", "-H", "topic", "-t", "Changes"]
URL = "https://gitcode.com/org/repo/merge_requests/7"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GC_TOKEN", "synthetic-only")
    client = MagicMock()
    client.get.return_value = {"number": 7, "body": "before", "html_url": URL}
    client.post.return_value = {"number": 7, "id": 987}
    client.patch.return_value = {"number": 7}
    client.upload_attachment.return_value = {"success": True, "path": "uploads/a/file.txt"}
    client.boards.return_value = [{"name": "Sprint", "id": "11"}, {"name": "Old", "id": "22"}]
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda _: client)
    monkeypatch.setattr("gitcode_cli.services.project_links.ProjectService", lambda *_: client)
    (tmp_path / "file.txt").write_text("example")

    def run(*args):
        return CliRunner().invoke(main, ["pr", "-R", "org/repo", *args], catch_exceptions=False)

    return client, run


@pytest.mark.parametrize("args", [CREATE, ["edit", "7"], ["comment", "7"], ["review", "7", "--comment"]])
def test_attach_appends_markdown_after_preflight(setup, args):
    client, run = setup
    result = run(*args, "--attach", "file.txt")
    assert result.exit_code == 0, result.output
    client.upload_attachment.assert_called_once_with("org", "repo", "file.txt", b"example")
    write = client.patch if args[0] == "edit" else client.post
    body = write.call_args.kwargs["json"]["body"]
    prefix = "before\n\n" if args[0] == "edit" else ""
    assert body == prefix + "[file.txt](https://api.gitcode.com/org/repo/attachment/uploads/a/file.txt)"
    if args[0] != "edit":
        assert result.output.strip() == URL


@pytest.mark.parametrize(
    "args",
    [
        [*CREATE, "--web"],
        [*CREATE, "--dry-run"],
        [*CREATE, "--head", "main"],
        [*CREATE, "--label", ""],
        [*CREATE, "--head", "invalid:bad..ref"],
        ["comment", "7", "--edit-last"],
        ["comment", "7", "--side", "RIGHT"],
        ["comment", "7", "--path", "path"],
        ["review", "7", "--approve"],
        ["edit", "topic"],
        ["edit", "0"],
        ["edit", "7", "-R", "other/repo"],
        ["edit", URL.replace("org/", "other/")],
        ["edit", "7", "--title", " "],
        ["edit", "7", "--add-label", "conflict", "--remove-label", "conflict"],
    ],
)
def test_invalid_parameters_never_upload_or_mutate(setup, args):
    client, run = setup
    result = run(*args, "--attach", "file.txt")
    assert result.exit_code != 0, result.output
    client.upload_attachment.assert_not_called()
    client.post.assert_not_called()
    client.patch.assert_not_called()


@pytest.mark.parametrize(
    "detail",
    [
        {"number": 6},
        {"number": 7, "html_url": URL + "0"},
        {"number": 7, "base": {"repo": {"full_name": "other/repo"}}},
        {"number": 7, "body": None},
    ],
)
def test_ambiguous_edit_does_not_upload(setup, detail):
    client, run = setup
    client.get.return_value = detail
    assert run("edit", "7", "--attach", "file.txt").exit_code != 0
    client.upload_attachment.assert_not_called()
    client.patch.assert_not_called()


def test_project_preflight_before_upload_and_link_after_create(setup):
    client, run = setup
    result = run(*CREATE, "--attach", "file.txt", "-p", "Sprint")
    assert result.exit_code == 0 and result.output.strip() == URL
    assert [c[0] for c in client.mock_calls] == ["boards", "upload_attachment", "post", "change_link"]
    client.change_link.assert_called_once_with("11", "repo", "pr", 7, remove=False)


@pytest.mark.parametrize("args", [[], ["--title", "New title"]])
def test_project_only_and_combined_edits(setup, args):
    client, run = setup
    result = run("edit", URL, *args, "--add-project", "Sprint", "--remove-project", "Old")
    assert result.exit_code == 0, result.output
    assert client.patch.call_count == bool(args)
    assert client.change_link.call_args_list == [
        call("11", "repo", "pr", 7, remove=False),
        call("22", "repo", "pr", 7, remove=True),
    ]
    if args:
        assert [c[0] for c in client.mock_calls] == ["get", "boards", "patch", "change_link", "change_link"]


def test_unresolved_board_prevents_upload_and_create(setup):
    client, run = setup
    result = run(*CREATE, "--project", "missing", "--attach", "file.txt")
    assert result.exit_code != 0
    client.upload_attachment.assert_not_called()
    client.post.assert_not_called()
    client.change_link.assert_not_called()


def test_changed_body_during_upload_refuses_overwrite(setup):
    client, run = setup
    client.get.side_effect = [{"number": 7, "body": "first"}, {"number": 7, "body": "concurrent edit"}]
    result = run("edit", "7", "--attach", "file.txt")
    assert result.exit_code == 1 and "Files uploaded" in result.output
    client.patch.assert_not_called()


def test_create_conflicting_response_never_links_a_different_target(setup):
    client, run = setup
    client.post.return_value = {"number": 7, "html_url": URL.replace("org/", "different/")}
    result = run(*CREATE, "-p", "Sprint")
    assert result.exit_code == 1 and "identity unconfirmed" in result.output
    client.change_link.assert_not_called()


def test_create_json_url_does_not_need_readback(setup):
    client, run = setup
    client.post.return_value = {"number": 7, "url": "https://api.gitcode.com/api/v5/repos/org/repo/pulls/7"}
    result = run(*CREATE, "--json", "url")
    assert json.loads(result.output) == {"url": URL}
    client.get.assert_not_called()


def test_list_ref_fallback_and_unknown_values(setup):
    client, run = setup
    client.get.return_value = [{"diff_refs": {"head_sha": "a" * 40, "base_sha": "b" * 40}}]
    result = run("list", "--json", "headRefOid,baseRefOid,mergeable,isCrossRepository,closed")
    assert json.loads(result.output) == [
        {
            "headRefOid": "a" * 40,
            "baseRefOid": "b" * 40,
            "mergeable": "UNKNOWN",
            "isCrossRepository": None,
            "closed": None,
        }
    ]


def test_board_error_does_not_retry_or_hide_created_pr(setup):
    client, run = setup
    client.change_link.side_effect = APIError("private")
    result = run(*CREATE, "-p", "Sprint", "--attach", "file.txt")
    assert result.exit_code == 1 and "Files were uploaded" in result.output and "PR #7 was written" in result.output
    assert "private" not in result.output
    assert client.change_link.call_count == client.post.call_count == client.upload_attachment.call_count == 1


def test_missing_creation_number_prevents_association(setup):
    client, run = setup
    client.post.return_value = {"id": 7}
    result = run(*CREATE, "-p", "Sprint")
    assert result.exit_code == 1 and "number was not confirmed" in result.output
    client.change_link.assert_not_called()


def test_failed_pr_write_after_upload_warns_and_stops(setup):
    client, run = setup
    client.post.side_effect = APIError("private")
    result = run(*CREATE, "--attach", "file.txt", "-p", "Sprint")
    assert result.exit_code == 1 and "Files uploaded" in result.output and "private" not in result.output
    client.change_link.assert_not_called()
    assert client.post.call_count == client.upload_attachment.call_count == 1


def test_comment_prefers_reported_fragment(setup):
    client, run = setup
    client.post.return_value = {"id": 99, "html_url": URL + "#server-fragment"}
    assert run("comment", "7", "-b", "ok").output.strip() == URL + "#server-fragment"


@pytest.mark.parametrize("command", ["view", "list", "status"])
def test_summary_fields_and_help(setup, command, monkeypatch):
    client, run = setup
    monkeypatch.setattr("gitcode_cli.commands.pr.get_current_git_branch", lambda: None)
    item = {
        "id": 98,
        "number": 7,
        "state": "merged",
        "mergeable": False,
        "added_lines": 5,
        "removed_lines": 0,
        "merged_by": {"login": "bob"},
        "draft": False,
        "project_id": 1,
        "head": {"repo": {"full_name": "fork/repo", "id": 2}},
        "closed_at": "2026-01-01",
    }
    expected = {
        "id": 98,
        "fullDatabaseId": 98,
        "closed": True,
        "closedAt": "2026-01-01",
        "mergeable": "CONFLICTING",
        "additions": 5,
        "deletions": 0,
        "headRepository": {"name": "repo", "id": 2},
        "headRepositoryOwner": {"login": "fork"},
        "isCrossRepository": True,
        "isDraft": False,
        "mergedBy": {"login": "bob"},
    }
    if command == "status":
        client.get.side_effect = [{"login": "me"}, [item], []]
    else:
        client.get.return_value = item if command == "view" else [item]
    args = ["view", "7"] if command == "view" else [command]
    result = run(*args, "--json", ",".join(expected))
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert (data["createdBy"][0] if command == "status" else data[0] if command == "list" else data) == expected
    help_text = run(command, "--help").output
    assert all(field in help_text for field in expected)


@pytest.mark.parametrize("command", ["list", "status"])
def test_collections_shared_across_groups(setup, command, monkeypatch):
    client, run = setup
    monkeypatch.setattr("gitcode_cli.commands.pr.get_current_git_branch", lambda: None)
    rows = [{"number": 7}]
    client.get.side_effect = ([{"login": "me"}, rows, rows] if command == "status" else [rows]) + [
        [{"filename": "test"}],
        [{"id": 3}],
        [{"number": 9}],
    ]
    result = run(command, "--json", "changedFiles,closingIssuesReferences,comments")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    if command == "status":
        assert data["createdBy"] == data["needsReview"]
        data = data["createdBy"]
    assert data[0]["changedFiles"] == 1 and data[0]["comments"] == [{"id": 3}]
    assert data[0]["closingIssuesReferences"][0]["number"] == 9


def test_collection_limit_precedes_additional_reads(setup):
    client, run = setup
    client.get.return_value = [{"number": n} for n in range(1, 32)]
    result = run("list", "-L", "31", "--json", "files")
    assert result.exit_code == 1 and "30 distinct" in result.output
    client.get.assert_called_once()


def test_selected_files_and_commits_fetch_once(setup):
    client, run = setup
    client.get.side_effect = [
        {"number": 7},
        [{"sha": "a" * 40, "commit": {"message": "Title\n\nDetails"}}],
        [{"filename": "x", "additions": 3, "deletions": 0}, {"filename": "binary", "additions": 0}],
    ]
    result = run("view", "7", "--json", "files,changedFiles,commits,additions,deletions")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["commits"] == [{"oid": "a" * 40, "messageHeadline": "Title", "messageBody": "Details"}]
    assert data["changedFiles"] == 2 and data["additions"] == 3 and data["deletions"] is None
    assert data["files"][0] == {"path": "x", "additions": 3, "deletions": 0}
    assert client.get.call_count == 3
