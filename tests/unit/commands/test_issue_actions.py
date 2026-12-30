"""Issue uploads and organization Kanban changes are ordered, separate operations."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, call

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.errors import APIError


@pytest.fixture
def actions(tmp_config_dir, monkeypatch):
    mock = MagicMock()
    mock.client.get.return_value = {"number": 7, "title": "Title", "body": "original", "full_name": "o/r"}
    mock.client.post.return_value = {"number": "7", "html_url": "https://gitcode.com/o/r/issues/7"}
    mock.client.patch.return_value = mock.client.post.return_value
    mock.client.upload_attachment.return_value = {"success": True, "path": "uploads/hash/file.txt"}
    mock.prepare.return_value = mock.apply
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda self: mock.client)
    monkeypatch.setattr("gitcode_cli.services.project_links.prepare_projects", mock.prepare)
    return mock


@pytest.fixture
def attachment(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("sample")
    return str(path)


def invoke(*args):
    return CliRunner().invoke(main, ["--token", "test-secret", "issue", "-R", "o/r", *args])


def test_create_upload_and_boards_run_in_order(actions, attachment):
    result = invoke("create", "-t", "Example", "--attach", attachment, "-p", "Triage", "-p", "Review")
    assert result.exit_code == 0 and "Files may remain" in result.output
    assert actions.mock_calls == [
        call.prepare("test-secret", "o", "r", "issue", ("Triage", "Review"), ()),
        call.client.get("/repos/o/r"),
        call.client.upload_attachment("o", "r", "file.txt", b"sample"),
        call.client.post(
            "/repos/o/issues",
            json={
                "repo": "r",
                "title": "Example",
                "body": "[file.txt](https://api.gitcode.com/o/r/attachment/uploads/hash/file.txt)",
            },
        ),
        call.apply(7),
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["create", "-t", "Title", "--web"],
        ["create", "-t", "Title", "-T", "missing"],
        ["comment", "7", "--delete-last"],
        ["comment", "7", "--web"],
        ["edit", "7", "8"],
        ["edit", "https://gitcode.com/o/wrong/issues/7"],
        ["edit", "7", "-t", ""],
    ],
)
def test_invalid_upload_targets_rejected_without_requests(actions, attachment, args):
    result = invoke(*args, "--attach", attachment)
    assert result.exit_code != 0 and result.output
    assert not actions.mock_calls


@pytest.mark.parametrize("command", ["edit", "comment"])
def test_wrong_issue_refuses_upload(actions, attachment, command):
    result = invoke(command, "8", "--attach", attachment)
    assert result.exit_code == 1 and "did not confirm" in result.output
    actions.client.upload_attachment.assert_not_called()


def test_comment_upload(actions, attachment):
    result = invoke("comment", "7", "--attach", attachment)
    assert result.exit_code == 0, result.output
    assert actions.client.post.call_args.kwargs["json"]["body"].startswith("[file.txt](")


def test_comment_edit_last_retains_text(actions, attachment):
    actions.client.get.side_effect = [
        {"number": "7"},
        {"login": "alice"},
        [{"id": 9, "body": "old", "user": {"login": "alice"}}],
    ]
    result = invoke("comment", "7", "--attach", attachment, "--edit-last")
    assert result.exit_code == 0, result.output
    assert actions.client.patch.call_args.kwargs["json"]["body"].startswith("old\n\n[file.txt](")


def test_edit_attachment_and_boards(actions, attachment):
    result = invoke("edit", "7", "--attach", attachment, "--add-project", "Next", "--remove-project", "Old")
    assert result.exit_code == 0, result.output
    actions.prepare.assert_called_once_with("test-secret", "o", "r", "issue", ("Next",), ("Old",))
    assert actions.client.patch.call_args.kwargs["json"]["body"].startswith("original\n\n[file.txt](")
    actions.apply.assert_called_once_with(7)


def test_edit_project_only_skips_patch(actions):
    result = invoke("edit", "7", "--remove-project", "Old")
    assert result.exit_code == 0, result.output
    actions.apply.assert_called_once_with(7)
    actions.client.patch.assert_not_called()


def test_board_preflight_precedes_every_write(actions, attachment):
    actions.prepare.side_effect = APIError("missing board")
    result = invoke("create", "-t", "T", "-p", "Missing", "--attach", attachment)
    assert result.exit_code == 1 and "missing board" in result.output
    assert not actions.client.mock_calls


def test_recovery_rechecks_boards_without_reupload(actions, attachment, tmp_config_dir):
    actions.client.post.side_effect = [
        APIError("timeout"),
        {"number": 7, "html_url": "https://gitcode.com/o/r/issues/7"},
    ]
    result = invoke("create", "-t", "T", "-p", "Sprint", "--attach", attachment)
    assert result.exit_code == 1 and "Files may remain" in result.output
    (draft,) = (tmp_config_dir / "issue-drafts").glob("*.json")
    result = CliRunner().invoke(
        main, ["--token", "test-secret", "issue", "create", "-R", "o/r", "--recover", str(draft)], input="y\n"
    )
    assert result.exit_code == 0 and "Sprint" in result.output
    assert actions.prepare.call_count == 2
    actions.apply.assert_called_once_with(7)
    actions.client.upload_attachment.assert_called_once()
    assert actions.client.post.call_args_list[0] == actions.client.post.call_args_list[1]


@pytest.mark.parametrize("repository", [None, {"full_name": "o/elsewhere"}, {"full_name": "Other / Display Name"}])
def test_unverified_repository_blocks_upload(actions, attachment, repository):
    actions.client.get.return_value = repository
    result = invoke("create", "-t", "T", "--attach", attachment)
    assert result.exit_code != 0 and "attachment repository" in result.output
    actions.client.upload_attachment.assert_not_called()


def test_board_only_action_rejects_mismatch(actions):
    actions.client.get.return_value = {"number": 7, "html_url": "https://gitcode.com/o/other/issues/7"}
    result = invoke("edit", "7", "--add-project", "Sprint")
    assert result.exit_code != 0 and "Kanban updates" in result.output
    actions.apply.assert_not_called()


def test_milestone_error_stops_upload(actions, attachment):
    actions.client.get.return_value = []
    result = invoke("edit", "7", "--attach", attachment, "-m", "Missing")
    assert result.exit_code == 1 and "could not resolve" in result.output
    actions.client.upload_attachment.assert_not_called()


def test_board_failure_after_create_does_not_retry_or_create_draft(actions, tmp_config_dir):
    actions.apply.side_effect = APIError("board closed")
    result = invoke("create", "-t", "T", "-b", "Body", "-p", "Old")
    assert result.exit_code == 1 and "no rollback" in result.output and "board closed" in result.output
    actions.client.post.assert_called_once()
    assert not (tmp_config_dir / "issue-drafts").exists()


def test_upload_fails_before_other_mutations(actions, attachment):
    actions.client.upload_attachment.side_effect = APIError("failed")
    result = invoke("edit", "7", "--attach", attachment, "--add-project", "Next")
    assert result.exit_code == 1 and "uploads confirmed" in result.output
    actions.client.patch.assert_not_called()
    actions.apply.assert_not_called()


@pytest.mark.parametrize("command", ["view", "list"])
def test_issue_fields_from_gitcode_v5(actions, command):
    item = {
        "number": 7,
        "issue_state": "closed",
        "finished_at": "2026-10-20",
        "assignee": {"login": "alice"},
        "issue_type_detail": {"id": 10, "title": "Bug"},
        "milestone": {"title": "Next", "due_on": "2027-01-01"},
    }
    actions.client.get.side_effect = [
        [item] if command == "list" else item,
        [{"id": 1, "emoji_name": "like"}, {"id": 2, "emoji_name": "like"}, {"id": 3, "emoji_name": "party"}],
    ]
    result = invoke(
        command,
        *(["7"] if command == "view" else []),
        "--json",
        "assignees,closed,closedAt,state,issueType,milestone,reactionGroups",
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    row = data[0] if command == "list" else data
    assert row["closed"] is None  # Workflow state alone cannot establish lifecycle closure.
    assert row["state"] == "CLOSED" and row["closedAt"] == "2026-10-20"
    assert row["assignees"][0]["login"] == "alice"
    assert row["issueType"] == {"name": "Bug", "id": 10}
    assert row["milestone"]["dueOn"] == "2027-01-01"
    counts = {group["content"]: group["users"]["totalCount"] for group in row["reactionGroups"]}
    assert counts["THUMBS_UP"] == 2 and counts["HOORAY"] == 1 and counts["EYES"] == 0
    actions.client.get.assert_called_with("/repos/o/r/issues/7/user_reactions", params={"page": 1, "per_page": 100})


def test_unknown_reaction_refuses_partial_output(actions):
    actions.client.get.side_effect = [{"number": "7"}, [{"id": 1, "emoji_name": "unknown"}]]
    result = invoke("view", "7", "--json", "reactionGroups")
    assert result.exit_code == 1 and "no partial totals" in result.output


@pytest.mark.parametrize("command", ["view", "list", "status"])
def test_supported_gh_json_fields_in_help(command):
    result = invoke(command, "--help")
    fields = result.output.split("JSON FIELDS")[1].split("\n\n")[0]
    assert all(field in fields for field in ("assignees", "author", "closedAt", "issueType", "milestone", "updatedAt"))
    assert ("reactionGroups" in fields) == (command != "status")
    assert "stateReason" not in fields and "isPinned" not in fields
