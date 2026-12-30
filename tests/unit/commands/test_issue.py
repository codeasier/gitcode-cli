"""Tests for gitcode_cli.commands.issue."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, call, patch

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.errors import APIError


@pytest.fixture
def runner(tmp_config_dir):
    return CliRunner()


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    client.get = MagicMock(return_value=[])
    client.post = MagicMock(
        return_value={"number": "42", "html_url": "https://example.com/42", "title": "Test", "id": 99}
    )
    client.patch = MagicMock(return_value={"number": "42", "html_url": "https://example.com/42", "title": "Test"})
    client.delete = MagicMock(return_value=None)

    from gitcode_cli import context

    monkeypatch.setattr(context.AppContext, "client", lambda self: client)
    return client


@pytest.fixture
def mock_repo(monkeypatch):
    from gitcode_cli import repo

    monkeypatch.setattr(repo, "resolve_repo", lambda x=None: ("owner", "repo"))
    import gitcode_cli.commands.issue as issue_mod

    monkeypatch.setattr(issue_mod, "resolve_repo", lambda x=None: ("owner", "repo"))


class TestIssueList:
    def test_default_renders_author_in_list_output(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": "1", "state": "open", "title": "First", "author": {"login": "alice"}},
            {"number": "2", "state": "open", "title": "Second"},
        ]
        result = runner.invoke(main, ["issue", "list"])
        assert result.exit_code == 0
        assert "#1\topen\tFirst\talice" in result.output
        assert "#2\topen\tSecond\t" in result.output
        mock_client.get.assert_called_once()

    def test_with_options(self, runner, mock_client, mock_repo):
        result = runner.invoke(
            main,
            [
                "issue",
                "list",
                "-s",
                "open",
                "-l",
                "bug",
                "-l",
                "help wanted",
                "-A",
                "user",
                "-a",
                "assignee",
                "-S",
                "search",
                "--milestone",
                "v1",
                "-L",
                "1",
            ],
        )
        assert result.exit_code == 0
        mock_client.get.assert_called_once_with(
            "/repos/owner/repo/issues",
            params={
                "state": "open",
                "labels": "bug,help wanted",
                "creator": "user",
                "assignee": "assignee",
                "search": "search",
                "milestone": "v1",
                "mention": None,
                "page": 1,
                "per_page": 1,
            },
        )

    def test_paginates_until_limit_met(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            [{"number": str(number), "state": "open", "title": f"Issue {number}"} for number in range(1, 101)],
            [{"number": str(number), "state": "open", "title": f"Issue {number}"} for number in range(101, 201)],
        ]

        result = runner.invoke(main, ["issue", "list", "-L", "150"])

        assert result.exit_code == 0
        assert mock_client.get.call_count == 2
        assert mock_client.get.call_args_list == [
            call(
                "/repos/owner/repo/issues",
                params={
                    "state": "open",
                    "labels": None,
                    "creator": None,
                    "assignee": None,
                    "milestone": None,
                    "mention": None,
                    "search": None,
                    "page": 1,
                    "per_page": 100,
                },
            ),
            call(
                "/repos/owner/repo/issues",
                params={
                    "state": "open",
                    "labels": None,
                    "creator": None,
                    "assignee": None,
                    "milestone": None,
                    "mention": None,
                    "search": None,
                    "page": 2,
                    "per_page": 100,
                },
            ),
        ]
        assert "#1\topen\tIssue 1" in result.output
        assert "#150\topen\tIssue 150" in result.output
        assert "#151" not in result.output

    def test_web_opens_issues_page_without_fetching(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "list", "--web"])
        assert result.exit_code == 0
        mock_client.get.assert_not_called()
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/issues")

    def test_author_me_resolves_to_current_login(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"number": "1", "state": "open", "title": "First", "author": {"login": "alice"}}],
        ]

        result = runner.invoke(main, ["issue", "list", "--author", "@me"])

        assert result.exit_code == 0
        assert mock_client.get.call_args_list == [
            call("/user"),
            call(
                "/repos/owner/repo/issues",
                params={
                    "state": "open",
                    "labels": None,
                    "creator": "alice",
                    "assignee": None,
                    "milestone": None,
                    "mention": None,
                    "search": None,
                    "page": 1,
                    "per_page": 30,
                },
            ),
        ]

    def test_json_fields(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"number": "1", "title": "T", "state": "open", "user": {"login": "alice"}}]
        result = runner.invoke(main, ["issue", "list", "--json", "number,title,state,author"])
        assert result.exit_code == 0
        (item,) = json.loads(result.output)
        assert item["number"] == 1
        assert item["state"] == "OPEN"
        assert item["author"]["login"] == "alice"

    def test_json_without_fields_lists_available_fields(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "list", "--json"])
        assert result.exit_code == 1
        assert "Available fields: assignees, author" in result.output
        mock_client.get.assert_not_called()

    def test_jq(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"number": "1", "title": "T"}]
        result = runner.invoke(main, ["issue", "list", "-q", ".[0].number"])
        assert result.exit_code == 0
        assert result.output.strip() == "1"

    def test_template(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"number": "1", "title": "T"}]
        result = runner.invoke(main, ["issue", "list", "-t", "{{.number}} {{.title}}"])
        assert result.exit_code == 0
        assert "1 T" in result.output

    def test_template_supports_list_range(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"number": "1", "title": "T"}, {"number": "2", "title": "U"}]
        result = runner.invoke(main, ["issue", "list", "-t", '{{range .}}{{.title}}{{"\\n"}}{{end}}'])
        assert result.exit_code == 0
        assert result.output.strip().splitlines() == ["T", "U"]

    def test_alias_ls(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"number": "1", "state": "open", "title": "T"}]
        result = runner.invoke(main, ["issue", "ls"])
        assert result.exit_code == 0
        assert "#1" in result.output

    def test_list_help_shows_default_limit(self, runner):
        result = runner.invoke(main, ["issue", "list", "--help"])
        assert result.exit_code == 0
        assert "Maximum number of items to fetch." in result.output
        assert "[default:" in result.output

    def test_list_app_remains_visible_and_unsupported(self, runner, mock_client, mock_repo):
        help_result = runner.invoke(main, ["issue", "list", "--help"])
        assert help_result.exit_code == 0
        assert "--app" in help_result.output
        assert "Unsupported on GitCode." in help_result.output

        result = runner.invoke(main, ["issue", "list", "--app", "github-actions"])
        assert result.exit_code != 0
        assert "GitCode issue API does not support --app filtering." in result.output
        assert "recognized but not implemented" not in result.output
        mock_client.get.assert_not_called()

    def test_rejects_invalid_state(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "list", "--state", "invalid_state"])
        assert result.exit_code != 0
        assert "Invalid value" in result.output
        mock_client.get.assert_not_called()

    def test_rejects_zero_limit(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "list", "-L", "0"])
        assert result.exit_code != 0
        assert "must be greater than 0" in result.output
        mock_client.get.assert_not_called()


class TestIssueView:
    def test_default_renders_metadata_lines(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {
            "number": "42",
            "title": "Test",
            "state": "open",
            "author": {"login": "alice"},
            "body": "Body",
            "html_url": "https://ex.com/42",
        }
        result = runner.invoke(main, ["issue", "view", "42"])
        assert result.exit_code == 0
        assert "Title:\tTest" in result.output
        assert "State:\topen" in result.output
        assert "Author:\talice" in result.output
        assert "Body:\nBody" in result.output
        mock_client.get.assert_called_with("/repos/owner/repo/issues/42")

    def test_web_uses_derived_issue_url_without_fetching(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "view", "42", "-w"])
        assert result.exit_code == 0
        mock_client.get.assert_not_called()
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/issues/42")

    def test_url(self, runner, mock_client):
        mock_client.get.return_value = {"number": "42", "title": "Test", "body": "Body"}
        result = runner.invoke(main, ["issue", "view", "https://gitcode.com/owner/repo/issues/42"])
        assert result.exit_code == 0
        mock_client.get.assert_called_with("/repos/owner/repo/issues/42")

    def test_json(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {
            "number": "42",
            "title": "Test",
            "state": "opened",
            "user": {"id": 7, "login": "alice"},
        }
        result = runner.invoke(main, ["issue", "view", "42", "--json", "number,state,author"])
        assert result.exit_code == 0
        assert json.loads(result.output) == {
            "number": 42,
            "state": "OPEN",
            "author": {"id": 7, "is_bot": False, "login": "alice", "name": "alice"},
        }

    def test_jq_uses_single_normalized_issue(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "title": "Test", "user": {"login": "alice"}}
        result = runner.invoke(main, ["issue", "view", "42", "--jq", ".author.login"])
        assert result.exit_code == 0
        assert json.loads(result.output) == "alice"

    def test_view_json_without_comments_only_reads_the_detail(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "title": "Test", "comments": 7}
        result = runner.invoke(main, ["issue", "view", "42", "--json", "number,title"])
        assert result.exit_code == 0
        assert json.loads(result.output) == {"number": 42, "title": "Test"}
        mock_client.get.assert_called_once_with("/repos/owner/repo/issues/42")

    def test_comments_default_keeps_metadata_and_comments(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {
                "number": "42",
                "title": "Test",
                "state": "open",
                "author": {"login": "alice"},
                "body": "Body",
                "html_url": "https://ex.com/42",
            },
            [
                {"id": 1, "body": "First comment"},
                {"id": 2, "body": "Second comment"},
            ],
        ]
        result = runner.invoke(main, ["issue", "view", "42", "--comments"])
        assert result.exit_code == 0
        assert "Title:\tTest" in result.output
        assert "Comments:" in result.output
        assert "- First comment" in result.output
        assert "- Second comment" in result.output

    def test_rejects_non_numeric_identifier(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "view", "not-a-number"])
        assert result.exit_code != 0
        assert "Issue identifier must be a number or a valid issue URL." in result.output
        mock_client.get.assert_not_called()

    def test_not_found_returns_friendly_error(self, runner, mock_client, mock_repo):
        from gitcode_cli.errors import APIError

        mock_client.get.side_effect = APIError("Issue not found", 404)
        result = runner.invoke(main, ["issue", "view", "42"])
        assert result.exit_code != 0


class TestIssueCreate:
    def test_create_help_documents_template_selection(self, runner):
        result = runner.invoke(main, ["issue", "create", "--help"])
        assert result.exit_code == 0
        assert "-T, --template" in result.output
        assert "Template file to use as the issue body" in result.output

    def test_default(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "create", "-t", "Test Title", "-b", "Body"])
        assert result.exit_code == 0
        mock_client.post.assert_called_once()
        args, kwargs = mock_client.post.call_args
        assert "/repos/owner/issues" in args[0]
        assert kwargs["json"]["title"] == "Test Title"

    def test_prompt_title(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "create", "-b", "Body"], input="Prompted Title\n")
        assert result.exit_code == 0
        assert "Prompted Title" in str(mock_client.post.call_args[1]["json"]["title"])

    def test_body_file(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "body.md"
        body_file.write_text("file body content")
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-F", str(body_file)])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "file body content"

    def test_template_file_sets_body(self, runner, mock_client, mock_repo, tmp_path):
        template_file = tmp_path / "bug.md"
        template_file.write_text("template body content")
        result = runner.invoke(main, ["issue", "create", "-t", "T", "--template", str(template_file)])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "template body content"

    def test_template_short_flag_sets_body(self, runner, mock_client, mock_repo, tmp_path):
        template_file = tmp_path / "bug.md"
        template_file.write_text("template body content")
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-T", str(template_file)])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "template body content"

    def test_template_rejects_other_body_sources(self, runner, mock_client, mock_repo, tmp_path):
        template_file = tmp_path / "bug.md"
        template_file.write_text("template body content")
        result = runner.invoke(
            main, ["issue", "create", "-t", "T", "--template", str(template_file), "--body", "inline"]
        )
        assert result.exit_code != 0
        assert "--template cannot be used with --body" in result.output
        mock_client.post.assert_not_called()

    def test_missing_template_file_returns_click_error(self, runner, mock_client, mock_repo, tmp_path):
        missing = tmp_path / "missing.md"
        result = runner.invoke(main, ["issue", "create", "-t", "T", "--template", str(missing)])
        assert result.exit_code != 0
        assert "Template file not found" in result.output
        mock_client.post.assert_not_called()

    def test_reads_body_from_stdin_when_body_file_is_dash(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-F", "-"], input="stdin body")
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "stdin body"

    def test_rejects_body_and_body_file_together(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "body.md"
        body_file.write_text("file body content")
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-b", "inline", "-F", str(body_file)])
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output.lower()
        mock_client.post.assert_not_called()

    def test_missing_body_file_returns_click_error(self, runner, mock_client, mock_repo, tmp_path):
        missing = tmp_path / "missing.md"
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-F", str(missing)])
        assert result.exit_code != 0
        assert "Body file not found" in result.output
        mock_client.post.assert_not_called()

    def test_rejects_title_longer_than_200_characters(self, runner, mock_client, mock_repo):
        title = "T" * 201
        result = runner.invoke(main, ["issue", "create", "-t", title, "-b", "Body"])
        assert result.exit_code != 0
        assert "title must be 200 characters or fewer" in result.output
        mock_client.post.assert_not_called()

    def test_allows_title_with_200_characters(self, runner, mock_client, mock_repo):
        title = "T" * 200
        result = runner.invoke(main, ["issue", "create", "-t", title, "-b", "Body"])
        assert result.exit_code == 0
        mock_client.post.assert_called_once()

    def test_missing_body_returns_usage_error_before_api_request(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "create", "-t", "T"])
        assert result.exit_code != 0
        assert "--title and --body are required when not running interactively" in result.output
        mock_client.post.assert_not_called()

    def test_web(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "create", "-t", "T", "-w"])
            assert result.exit_code == 0
            mock_browser.assert_called_once()

    def test_web_opens_create_page_without_post(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "create", "-t", "T", "--web"])
        assert result.exit_code == 0
        mock_client.post.assert_not_called()
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/issues/new")

    def test_alias_new(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "new", "-t", "T", "-b", "Body"])
        assert result.exit_code == 0
        mock_client.post.assert_called_once()

    def test_with_options(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"name": "bug"}]
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-b", "Body", "-a", "user", "-l", "bug", "-m", "1"])
        assert result.exit_code == 0
        json_data = mock_client.post.call_args[1]["json"]
        assert json_data["assignee"] == "user"
        assert json_data["labels"] == "bug"
        assert json_data["milestone"] == 1

    def test_unknown_label_returns_error_before_create(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"name": "bug"}]
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-b", "Body", "-l", "missing"])
        assert result.exit_code != 0
        assert "could not add label: 'missing' not found" in result.output
        mock_client.post.assert_not_called()

    def test_milestone_name_resolves_to_number(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"title": "v1.0", "number": 7}]
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-b", "Body", "-m", "v1.0"])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["milestone"] == 7

    def test_missing_milestone_name_returns_error_before_create(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"title": "v2.0", "number": 8}]
        result = runner.invoke(main, ["issue", "create", "-t", "T", "-b", "Body", "-m", "v1.0"])
        assert result.exit_code != 0
        assert "could not resolve milestone: 'v1.0' not found" in result.output
        mock_client.post.assert_not_called()

    def test_editor_takes_first_line_as_title(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr(
            "gitcode_cli.commands.issue.get_body_from_options",
            lambda **kwargs: "Editor Title\n\nissue body from editor",
        )
        result = runner.invoke(main, ["issue", "create", "--editor"])
        assert result.exit_code == 0
        assert "Title:" not in result.output
        assert mock_client.post.call_args[1]["json"]["title"] == "Editor Title"
        assert mock_client.post.call_args[1]["json"]["body"] == "issue body from editor"

    def test_editor_uses_body_helper_and_posts_saved_content(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr(
            "gitcode_cli.commands.issue.get_body_from_options", lambda **kwargs: "issue body from editor"
        )
        result = runner.invoke(main, ["issue", "create", "--editor", "-t", "Title"])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "issue body from editor"

    def test_editor_closed_without_saving_returns_error(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr("gitcode_cli.commands.issue.get_body_from_options", lambda **kwargs: None)
        result = runner.invoke(main, ["issue", "create", "--editor", "-t", "Title"])
        assert result.exit_code != 0
        assert "Editor was closed without saving an issue body." in result.output
        mock_client.post.assert_not_called()


class TestIssueGh2108:
    def test_status_selects_issue_fields_inside_queues(self, runner, monkeypatch):
        data = {
            "assigned": [{"number": "2", "state": "opened", "title": "Example"}],
            "createdBy": [],
            "mentioned": None,
        }
        monkeypatch.setattr("gitcode_cli.commands.issue.repository_issue_status", lambda *_, **__: data)
        result = runner.invoke(main, ["issue", "status", "-R", "o/r", "--json", "number,state,url"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == {
            "assigned": [{"number": 2, "state": "OPEN", "url": "https://gitcode.com/o/r/issues/2"}],
            "createdBy": [],
            "mentioned": None,
        }

    def test_missing_metadata_filters(self, runner, mock_client):
        mock_client.get.return_value = [
            {"number": 1, "assignee": {"login": "alice"}},
            {"number": 2, "labels": [{"name": "bug"}]},
            {"number": 3, "assignees": [], "labels": []},
        ]
        result = runner.invoke(
            main, ["issue", "list", "-R", "o/r", "-S", "no:assignee no:label no:milestone", "--json", "number"]
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == [{"number": 3}]
        assert mock_client.get.call_args.kwargs["params"]["milestone"] == "none"

    @pytest.mark.parametrize(
        "args",
        [
            "lock 1 --reason spam",
            "unlock 1",
            "pin 1",
            "unpin 1",
            "transfer 1 o/other",
            "artifact create 1 file --name test",
            "artifact delete 1 2 --yes",
            "artifact download 1 2 --clobber -D output",
            "artifact edit 1 2 --restore-version 2",
            "artifact list 1 --type markdown -L 2",
            "artifact view 1 2 --version 1 --web",
            "create --blocked-by 2",
            "create --parent 1",
            "create --blocking 1",
            "edit 1 --remove-type",
            "edit 1 --remove-parent",
            "edit 1 --add-sub-issue 3",
            "edit 1 --remove-blocking 3",
        ],
    )
    def test_unavailable_operations_stop_before_request(self, runner, mock_client, args):
        result = runner.invoke(main, ["issue", "-R", "o/r", *args.split()])
        assert result.exit_code == 1 and "no request sent" in result.output
        assert not mock_client.mock_calls

    def test_type_and_label_filter_before_limit(self, runner, mock_client):
        labels = [{"name": "bug"}, {"name": "docs"}]
        mock_client.get.side_effect = [
            [{"number": 1, "issue_type": "Task", "labels": labels}],
            [{"number": 2, "issue_type": "Bug", "labels": labels[:1]}],
            [{"number": 3, "issue_type_detail": {"title": "Bug"}, "labels": labels}],
        ]
        result = runner.invoke(
            main,
            [
                "issue",
                "-R",
                "o/r",
                "list",
                "-m",
                "Milestone",
                "--type",
                "bug",
                "-L",
                "1",
                "-l",
                "bug,docs",
                "-S",
                "error sort:created-asc",
                "--json",
                "number,issueType",
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == [{"number": 3, "issueType": {"name": "Bug"}}]
        params = mock_client.get.call_args.kwargs["params"]
        assert params["page"] == 3 and params["milestone"] == "Milestone"
        assert (params["search"], params["sort"], params["direction"]) == ("error", "created", "asc")

    def test_template_path_and_multiple_assignees(self, runner, mock_client):
        mock_client.get.return_value = {"login": "alice"}
        result = runner.invoke(
            main,
            [
                "issue",
                "-R",
                "o/r",
                "new",
                "-t",
                "Example",
                "-a",
                "@me,bob",
                "-a",
                "alice",
                "--type",
                "Bug",
                "-T",
                ".gitcode/ISSUE_TEMPLATE/bug.md",
            ],
        )
        assert result.exit_code == 0, result.output
        mock_client.get.assert_called_once_with("/user")
        assert mock_client.post.call_args.kwargs["json"] == {
            "repo": "r",
            "title": "Example",
            "body": "",
            "assignee": "alice,bob",
            "issue_type": "Bug",
            "template_path": ".gitcode/ISSUE_TEMPLATE/bug.md",
        }

    def test_recover_confirms_before_creating(self, runner, mock_client, tmp_path):
        path = tmp_path / "draft.json"
        path.write_text(json.dumps({"Type": 0, "Title": "Saved", "Body": "Text", "Assignees": ["alice"]}))
        args = ["issue", "-R", "o/r", "create", "--recover", str(path)]
        assert runner.invoke(main, args, input="n\n").exit_code == 1
        assert not mock_client.mock_calls
        assert runner.invoke(main, args, input="y\n").exit_code == 0
        assert mock_client.post.call_args.kwargs["json"] == {
            "repo": "r",
            "title": "Saved",
            "body": "Text",
            "assignee": "alice",
        }

    def test_batch_resolves_targets_before_writing(self, runner, mock_client):
        for invalid in ("bogus", "https://gitcode.com/o/other/issues/2"):
            result = runner.invoke(main, ["issue", "-R", "o/r", "edit", "1", invalid, "-t", "Updated"])
            assert result.exit_code != 0
            assert not mock_client.mock_calls

    def test_batch_merges_assignees_and_milestone_by_title(self, runner, mock_client):
        current = {"title": "Existing", "assignees": [{"login": "alice"}, {"login": "bob"}]}
        mock_client.get.side_effect = [[{"title": "Next", "number": 7}], current] * 2
        result = runner.invoke(
            main,
            [
                "issue",
                "-R",
                "o/r",
                "edit",
                "1",
                "#2",
                "1",
                "-m",
                "Next",
                "--type",
                "Bug",
                "--add-assignee",
                "new,bob",
                "--add-assignee",
                "another",
                "--remove-assignee",
                "alice",
            ],
        )
        assert result.exit_code == 0, result.output
        assert mock_client.patch.call_args_list == [
            call(
                f"/repos/o/issues/{n}",
                json={
                    "repo": "r",
                    "title": "Existing",
                    "assignee": "bob,new,another",
                    "milestone": 7,
                    "issue_type": "Bug",
                },
            )
            for n in (1, 2)
        ]

    def test_history_checks_all_pages_and_owner(self, runner, mock_client):
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"id": i, "user": {"login": "alice"}} for i in range(1, 101)],
            [{"id": 102, "user": {"login": "bob"}}, {"id": 101, "user": {"login": "alice"}}],
        ]
        result = runner.invoke(main, ["issue", "-R", "o/r", "comment", "1", "--delete-last", "--yes"])
        assert result.exit_code == 0, result.output
        mock_client.delete.assert_called_once_with("/repos/o/r/issues/comments/101")

    @pytest.mark.parametrize("args", ["close 1 --duplicate-of 1", "comment 1 --web --delete-last", "edit 1 --bogus"])
    def test_invalid_combinations(self, runner, mock_client, args):
        result = runner.invoke(main, ["issue", "-R", "o/r", *args.split()])
        assert result.exit_code != 0
        assert not mock_client.mock_calls


class TestIssueClose:
    def test_default(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        result = runner.invoke(main, ["issue", "close", "42"])
        assert result.exit_code == 0
        assert "Closed issue #42" in result.output
        mock_client.patch.assert_called_once()

    def test_url(self, runner, mock_client):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        result = runner.invoke(main, ["issue", "close", "https://gitcode.com/owner/repo/issues/42"])
        assert result.exit_code == 0
        mock_client.patch.assert_called_once()

    def test_close_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        mock_client.patch.return_value = {"iid": "42", "state": "closed"}
        result = runner.invoke(main, ["issue", "close", "42"])
        assert result.exit_code == 0
        assert "Closed issue #42" in result.output

    def test_close_duplicate_of_posts_comment_then_closes_with_approximation_note(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        mock_client.patch.return_value = {"number": "42", "state": "closed"}

        result = runner.invoke(main, ["issue", "close", "42", "--duplicate-of", "12"])

        assert result.exit_code == 0
        assert "Closed issue #42" in result.output
        assert "GitCode-limited approximation" in result.output
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/issues/42/comments",
            json={"body": "This issue is considered a duplicate of 12."},
        )
        mock_client.patch.assert_called_once()
        assert mock_client.method_calls == [
            call.get("/repos/owner/repo/issues/42"),
            call.post(
                "/repos/owner/repo/issues/42/comments",
                json={"body": "This issue is considered a duplicate of 12."},
            ),
            call.patch("/repos/owner/issues/42", json={"repo": "repo", "state": "close", "title": "Test"}),
        ]

    def test_close_duplicate_of_preserves_comment_without_reason(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        mock_client.patch.return_value = {"number": "42", "state": "closed"}

        result = runner.invoke(
            main,
            ["issue", "close", "42", "--duplicate-of", "12", "--comment", "Superseded"],
        )

        assert result.exit_code == 0
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/issues/42/comments",
            json={"body": "Superseded\n\nThis issue is considered a duplicate of 12."},
        )
        patch_kwargs = mock_client.patch.call_args.kwargs
        assert patch_kwargs["json"] == {"repo": "repo", "state": "close", "title": "Test"}

    def test_close_duplicate_of_help_describes_approximation(self, runner):
        result = runner.invoke(main, ["issue", "close", "--help"])

        assert result.exit_code == 0
        assert "GitCode-limited duplicate approximation" in result.output
        assert "native duplicate" not in result.output.lower()

    def test_close_rejects_non_numeric_identifier(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "close", "not-a-number"])
        assert result.exit_code != 0
        assert "Issue identifier must be a number or a valid issue URL." in result.output
        mock_client.patch.assert_not_called()


class TestIssueCloseIdempotency:
    def test_close_already_closed_issue_is_idempotent(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "closed"}
        result = runner.invoke(main, ["issue", "close", "42"])
        assert result.exit_code == 0
        assert "already closed" in result.output.lower()
        mock_client.patch.assert_not_called()
        mock_client.post.assert_not_called()

    def test_close_already_closed_issue_still_posts_explicit_comment(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "closed"}
        result = runner.invoke(main, ["issue", "close", "42", "-c", "done"])
        assert result.exit_code == 0
        assert "already closed; posted comment" in result.output.lower()
        mock_client.post.assert_called_once()
        mock_client.patch.assert_not_called()

    def test_close_with_comment_and_reason_rejects_before_comment(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        mock_client.patch.return_value = {"number": "42", "state": "closed"}
        result = runner.invoke(main, ["issue", "close", "42", "-c", "done", "-r", "completed"])
        assert result.exit_code == 1
        assert "no verified GitCode API contract for closing reasons" in result.output
        mock_client.get.assert_not_called()
        mock_client.post.assert_not_called()
        mock_client.patch.assert_not_called()

    @pytest.mark.parametrize("reason", ["completed", "not_planned", "not planned"])
    def test_close_with_reason_never_sends_unverified_field(self, runner, mock_client, mock_repo, reason):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test"}
        mock_client.patch.return_value = {"number": "42", "state": "closed"}
        result = runner.invoke(main, ["issue", "close", "42", "-r", reason])
        assert result.exit_code == 1
        assert "No request was sent" in result.output
        mock_client.get.assert_not_called()
        mock_client.post.assert_not_called()
        mock_client.patch.assert_not_called()


class TestIssueComment:
    def test_default(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "42", "-b", "hi"])
        assert result.exit_code == 0
        assert "https://example.com/42" in result.output
        mock_client.post.assert_called_once()

    def test_comment_missing_html_url_falls_back_to_comment_anchor(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"id": 99}
        result = runner.invoke(main, ["issue", "comment", "42", "-b", "hi"])
        assert result.exit_code == 0
        assert "https://gitcode.com/owner/repo/issues/42#issuecomment-99" in result.output

    @pytest.mark.parametrize(
        "args",
        [
            ["--body", "hi", "--body-file", "comment.md"],
            ["--body", "hi", "--editor"],
            ["--body", "hi", "--web"],
            ["--body-file", "comment.md", "--editor"],
            ["--body-file", "comment.md", "--web"],
            ["--editor", "--web"],
        ],
    )
    def test_body_sources_are_mutually_exclusive(self, runner, mock_client, mock_repo, args):
        result = runner.invoke(main, ["issue", "comment", "42", *args])
        assert result.exit_code != 0
        assert "specify only one of --body, --body-file, --editor, or --web" in result.output
        mock_client.post.assert_not_called()

    def test_prompt_body(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "42"], input="comment body\n")
        assert result.exit_code == 0
        assert "comment body" in str(mock_client.post.call_args[1]["json"]["body"])

    def test_body_file(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "comment.md"
        body_file.write_text("file comment")
        result = runner.invoke(main, ["issue", "comment", "42", "-F", str(body_file)])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "file comment"

    def test_editor(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr("gitcode_cli.commands.issue.get_body_from_options", lambda **kwargs: "edited comment")
        result = runner.invoke(main, ["issue", "comment", "42", "-e"])
        assert result.exit_code == 0
        assert mock_client.post.call_args[1]["json"]["body"] == "edited comment"

    def test_editor_cancel_returns_error(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr("gitcode_cli.commands.issue.get_body_from_options", lambda **kwargs: None)
        result = runner.invoke(main, ["issue", "comment", "42", "-e"])
        assert result.exit_code != 0
        assert "Editor was closed without saving a comment." in result.output
        mock_client.post.assert_not_called()

    def test_edit_last_editor_cancel_returns_error(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr("gitcode_cli.commands.issue.get_body_from_options", lambda **kwargs: None)
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last", "-e"])
        assert result.exit_code != 0
        assert "Editor was closed without saving a comment." in result.output
        mock_client.get.assert_not_called()
        mock_client.patch.assert_not_called()
        mock_client.post.assert_not_called()

    def test_web_opens_issue_page_without_posting(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "comment", "42", "--web"])
        assert result.exit_code == 0
        mock_client.post.assert_not_called()
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/issues/42")

    def test_comment_rejects_non_numeric_identifier(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "not-a-number", "-b", "hi"])
        assert result.exit_code != 0
        assert "Issue identifier must be a number or a valid issue URL." in result.output
        mock_client.post.assert_not_called()

    def test_edit_last_requires_body_in_non_interactive_mode(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last"])
        assert result.exit_code != 0
        assert "--body or --body-file is required when not running interactively" in result.output
        mock_client.get.assert_not_called()
        mock_client.patch.assert_not_called()

    def test_edit_last_updates_last_owned_comment(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"id": 11, "user": {"login": "alice"}, "body": "old"}],
        ]
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last", "-b", "new body"])
        assert result.exit_code == 0
        assert "https://example.com/42" in result.output
        assert mock_client.patch.call_args.kwargs["json"]["body"] == "new body"
        assert "/issues/comments/11" in mock_client.patch.call_args.args[0]

    def test_edit_last_editor_updates_last_owned_comment(self, runner, mock_client, mock_repo, monkeypatch):
        monkeypatch.setattr("gitcode_cli.commands.issue.get_body_from_options", lambda **kwargs: "edited body")
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"id": 11, "user": {"login": "alice"}, "body": "old"}],
        ]
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last", "--editor"])
        assert result.exit_code == 0
        assert mock_client.patch.call_args.kwargs["json"]["body"] == "edited body"

    @pytest.mark.parametrize("args", [["--body", "hi"], ["--body-file", "comment.md"], ["--editor"]])
    def test_delete_last_rejects_body_sources(self, runner, mock_client, mock_repo, args):
        result = runner.invoke(main, ["issue", "comment", "42", "--delete-last", "--yes", *args])
        assert result.exit_code != 0
        assert "--delete-last cannot be used with --body, --body-file, or --editor." in result.output
        mock_client.get.assert_not_called()
        mock_client.delete.assert_not_called()

    def test_edit_last_succeeds_when_update_returns_none(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"id": 11, "user": {"login": "alice"}, "body": "old"}],
        ]
        mock_client.patch.return_value = None
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last", "-b", "new body"])
        assert result.exit_code == 0
        assert "https://gitcode.com/owner/repo/issues/42" in result.output

    def test_edit_last_create_if_none_creates_comment(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"id": 11, "user": {"login": "bob"}, "body": "other"}],
        ]
        mock_client.post.return_value = {"id": 22, "html_url": "https://example.com/comments/22"}
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last", "--create-if-none", "-b", "new body"])
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"]["body"] == "new body"

    def test_delete_last_requires_confirmation_by_default(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "42", "--delete-last"], input="n\n")
        assert result.exit_code != 0
        assert "Aborted." in result.output
        mock_client.delete.assert_not_called()

    def test_delete_last_yes_skips_confirmation(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {"login": "alice"},
            [{"id": 11, "author": {"login": "alice"}, "body": "old"}],
        ]
        result = runner.invoke(main, ["issue", "comment", "42", "--delete-last", "--yes"])
        assert result.exit_code == 0
        mock_client.delete.assert_called_once()

    def test_create_if_none_requires_edit_last(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "42", "--create-if-none", "-b", "new body"])
        assert result.exit_code != 0
        assert "only be used together with --edit-last" in result.output

    def test_yes_requires_delete_last(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "comment", "42", "--yes", "-b", "new body"])
        assert result.exit_code != 0
        assert "can only be used together with --delete-last" in result.output

    def test_history_management_refuses_when_current_user_is_unverifiable(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [{}, []]
        result = runner.invoke(main, ["issue", "comment", "42", "--edit-last", "-b", "new body"])
        assert result.exit_code != 0
        assert "refusing to edit or delete comments safely" in result.output

    def test_help_includes_examples(self, runner):
        result = runner.invoke(main, ["issue", "comment", "--help"])
        assert result.exit_code == 0
        assert "EXAMPLES" in result.output
        assert 'gc issue comment 123 --body "I have a question"' in result.output


class TestIssueReopen:
    def test_default(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "closed", "title": "Test issue"}
        mock_client.patch.return_value = {"number": "42", "state": "open", "title": "Test issue"}
        result = runner.invoke(main, ["issue", "reopen", "42"])
        assert result.exit_code == 0
        assert "✓ Reopened issue #42 (Test issue)" in result.output
        mock_client.patch.assert_called_once()

    def test_url(self, runner, mock_client):
        mock_client.get.return_value = {"number": "42", "state": "closed", "title": "Test"}
        result = runner.invoke(main, ["issue", "reopen", "https://gitcode.com/owner/repo/issues/42"])
        assert result.exit_code == 0

    def test_with_comment(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "closed", "title": "Test"}
        result = runner.invoke(main, ["issue", "reopen", "42", "--comment", "Reopening for review"])
        assert result.exit_code == 0
        assert mock_client.patch.call_args_list[0].args[0] == "/repos/owner/issues/42"
        assert mock_client.post.call_args_list[0].args[0] == "/repos/owner/repo/issues/42/comments"
        assert mock_client.mock_calls[1][0] == "patch"
        assert mock_client.mock_calls[2][0] == "post"
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/issues/42/comments", json={"body": "Reopening for review"}
        )

    def test_with_comment_does_not_comment_when_reopen_fails(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "closed", "title": "Test"}
        mock_client.patch.side_effect = RuntimeError("boom")
        result = runner.invoke(main, ["issue", "reopen", "42", "--comment", "Reopening for review"])
        assert result.exit_code != 0
        mock_client.post.assert_not_called()

    def test_reopen_rejects_non_numeric_identifier(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "reopen", "not-a-number"])
        assert result.exit_code != 0
        assert "Issue identifier must be a number or a valid issue URL." in result.output
        mock_client.patch.assert_not_called()


class TestIssueReopenIdempotency:
    def test_reopen_already_open_issue_is_idempotent(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": "42", "state": "open", "title": "Test issue"}
        result = runner.invoke(main, ["issue", "reopen", "42"])
        assert result.exit_code == 0
        assert "! Issue #42 (Test issue) is already open" in result.output
        mock_client.patch.assert_not_called()


class TestIssueEdit:
    @pytest.fixture(autouse=True)
    def current_issue(self, mock_client):
        mock_client.get.return_value = {"number": "42", "title": "Current"}

    def test_default(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-t", "New", "-b", "New body"])
        assert result.exit_code == 0
        assert "https://example.com/42" in result.output
        json_data = mock_client.patch.call_args[1]["json"]
        assert json_data["title"] == "New"
        assert json_data["body"] == "New body"

    def test_with_assignee_label(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-a", "user", "-l", "bug"])
        assert result.exit_code == 0
        json_data = mock_client.patch.call_args[1]["json"]
        assert json_data["assignee"] == "user"
        assert json_data["labels"] == "bug"

    def test_supports_multiple_labels(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-l", "bug", "-l", "docs"])
        assert result.exit_code == 0
        json_data = mock_client.patch.call_args[1]["json"]
        assert json_data["labels"] == "bug,docs"

    def test_remove_assignee(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "--remove-assignee", "user"])
        assert result.exit_code == 0
        json_data = mock_client.patch.call_args[1]["json"]
        assert json_data["assignee"] == ""

    def test_remove_label(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"title": "Current", "labels": [{"name": "bug"}, {"name": "docs"}]}
        result = runner.invoke(main, ["issue", "edit", "42", "--remove-label", "bug"])
        assert result.exit_code == 0
        json_data = mock_client.patch.call_args[1]["json"]
        assert json_data["labels"] == "docs"

    def test_unknown_milestone_title(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-m", "v1.0"])
        assert result.exit_code != 0
        assert "could not resolve milestone: 'v1.0' not found" in result.output
        mock_client.patch.assert_not_called()

    def test_milestone_number(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-m", "1"])
        assert result.exit_code == 0
        assert mock_client.patch.call_args[1]["json"]["milestone"] == 1

    def test_remove_milestone_sends_zero(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "--remove-milestone"])
        assert result.exit_code == 0
        assert mock_client.patch.call_args[1]["json"]["milestone"] == 0

    def test_remove_milestone_overrides_milestone_number(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-m", "1", "--remove-milestone"])
        assert result.exit_code == 0
        assert mock_client.patch.call_args[1]["json"]["milestone"] == 0

    def test_body_and_body_file_are_mutually_exclusive(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "body.md"
        body_file.write_text("file body")
        result = runner.invoke(main, ["issue", "edit", "42", "-b", "inline body", "-F", str(body_file)])
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output.lower()
        mock_client.patch.assert_not_called()

    def test_body_file_can_read_from_stdin(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42", "-F", "-"], input="stdin body\n")
        assert result.exit_code == 0
        assert mock_client.patch.call_args[1]["json"]["body"] == "stdin body\n"

    def test_rejects_empty_edit(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "edit", "42"])
        assert result.exit_code != 0
        assert "must specify at least one field to edit" in result.output
        mock_client.patch.assert_not_called()

    def test_url(self, runner, mock_client):
        result = runner.invoke(main, ["issue", "edit", "https://gitcode.com/owner/repo/issues/42", "-t", "New"])
        assert result.exit_code == 0

    def test_edit_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"iid": "42", "title": "New"}
        result = runner.invoke(main, ["issue", "edit", "42", "-t", "New"])
        assert result.exit_code == 0
        assert "Edited issue #42" in result.output


class TestIssueDelete:
    def test_delete_requires_confirmation_by_default(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "delete", "42"], input="n\n")
        assert result.exit_code != 0
        assert "Delete issue owner/repo#42?" in result.output
        assert "Aborted." in result.output
        mock_client.delete.assert_not_called()

    def test_delete_yes_skips_confirmation(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "delete", "42", "--yes"])
        assert result.exit_code == 0
        assert "Deleted issue owner/repo#42" in result.output
        mock_client.delete.assert_called_once_with("/repos/owner/repo/issues/42")

    def test_delete_url_yes_skips_confirmation(self, runner, mock_client):
        result = runner.invoke(main, ["issue", "delete", "https://gitcode.com/owner/repo/issues/42", "--yes"])
        assert result.exit_code == 0
        assert "Deleted issue owner/repo#42" in result.output
        mock_client.delete.assert_called_once_with("/repos/owner/repo/issues/42")


class TestIssueDevelop:
    def test_develop_validates_issue_before_opening_browser(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "develop", "42"])
        assert result.exit_code == 0
        assert "does not create a local branch" in result.output
        mock_client.get.assert_called_once_with("/repos/owner/repo/issues/42")
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/issues/42")

    def test_develop_does_not_open_browser_when_validation_fails(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = APIError("Not Found", status_code=404)

        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "develop", "42"])

        assert result.exit_code == 1
        assert "error: Not Found" in result.output
        mock_client.get.assert_called_once_with("/repos/owner/repo/issues/42")
        mock_browser.assert_not_called()

    def test_develop_help_marks_nonatomic_linking_limit(self, runner):
        result = runner.invoke(main, ["issue", "develop", "--help"])
        assert result.exit_code == 0
        assert "no verified atomic create-and-link operation" in result.output

    @pytest.mark.parametrize("branches", [["main", "fix/one"], []])
    def test_develop_lists_only_linked_branches(self, runner, mock_client, mock_repo, branches):
        mock_client.get.return_value = branches
        with patch("gitcode_cli.commands.issue.open_in_browser") as browser:
            result = runner.invoke(main, ["issue", "develop", "-l", "42"])
        assert result.exit_code == 0, result.output
        assert result.output.splitlines() == branches
        mock_client.get.assert_called_once_with("/repos/owner/repo/issues/42/related_branches")
        browser.assert_not_called()

    @pytest.mark.parametrize("branches", [None, {}, [""], ["first", "\x1b[1A"], [{"ref": "main"}]])
    def test_develop_list_rejects_malformed_responses(self, runner, mock_client, mock_repo, branches):
        mock_client.get.return_value = branches
        result = runner.invoke(main, ["issue", "develop", "42", "--list"])
        assert result.exit_code == 1 and "Unrecognized GitCode linked-branch" in result.output
        assert "first" not in result.output

    def test_develop_list_rejects_creation_options(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["issue", "develop", "42", "--list", "--name", "unused"])
        assert result.exit_code == 2 and "--list cannot be combined" in result.output
        assert mock_client.mock_calls == []

    @pytest.mark.parametrize(
        "args",
        [
            ["--base", "main"],
            ["--name", "feature-42"],
            ["--base", "main", "--name", "feature-42"],
        ],
    )
    def test_rejects_unconfirmed_issue_before_creating_branch(self, runner, mock_client, mock_repo, args):
        with patch("gitcode_cli.commands.issue.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["issue", "develop", "42", *args])

        assert result.exit_code != 0
        assert "did not confirm the requested issue" in result.output
        mock_client.post.assert_not_called()
        mock_browser.assert_not_called()
