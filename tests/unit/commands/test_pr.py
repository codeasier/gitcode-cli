from __future__ import annotations

import inspect
import json
from unittest.mock import MagicMock, call, patch

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.errors import APIError, NetworkError
from gitcode_cli.pr_git import PRHead


def _cli_runner() -> CliRunner:
    """Unmixed streams so audit tests can read stdout/stderr on Click 8.0/8.1."""
    params = inspect.signature(CliRunner.__init__).parameters
    if "mix_stderr" in params:
        return CliRunner(mix_stderr=False)
    return CliRunner()


def _stderr_text(result) -> str:
    try:
        return result.stderr or ""
    except ValueError:
        return ""


def _output_text(result) -> str:
    return f"{result.stdout or ''}{_stderr_text(result)}"


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    client.get = MagicMock(return_value=[])
    client.post = MagicMock(
        return_value={"number": 42, "html_url": "https://example.com/42", "title": "Test", "head": {"ref": "feature"}}
    )
    client.patch = MagicMock(return_value={"number": 42, "html_url": "https://example.com/42", "title": "Test"})
    client.put = MagicMock(return_value={"merged": True, "message": "Merged"})
    client.delete = MagicMock(return_value=None)
    client.request = MagicMock(return_value="diff text")

    from gitcode_cli import context

    monkeypatch.setattr(context.AppContext, "client", lambda self: client)
    return client


@pytest.fixture
def mock_repo(monkeypatch):
    from gitcode_cli import repo

    monkeypatch.setattr(repo, "resolve_repo", lambda x=None: ("owner", "repo"))
    monkeypatch.setattr("gitcode_cli.commands.pr.resolve_repo", lambda x=None: ("owner", "repo"))


@pytest.mark.parametrize(
    "args",
    [
        ["lock", "1", "-r", "spam"],
        ["unlock", "1"],
        ["update-branch", "1", "--rebase"],
        ["create", "--no-maintainer-edit"],
        ["list", "--app", "app"],
    ],
)
def test_pr_platform_gaps_stop_before_requests(args, runner, mock_client):
    result = runner.invoke(main, ["pr", *args])
    assert result.exit_code == 1 and "GitCode" in result.output
    assert not mock_client.mock_calls


@pytest.mark.parametrize("content", ["{", "[]", '{"title":""}', '{"title":"ok","body":false}'])
def test_pr_invalid_recovery_never_submits(tmp_path, runner, mock_client, content):
    saved = tmp_path / "saved.json"
    saved.write_text(content)
    result = runner.invoke(main, ["pr", "create", "-R", "o/r", "--recover", str(saved), "-B", "base", "-H", "head"])
    assert result.exit_code != 0 and "--recover" in result.output
    assert not mock_client.mock_calls


@pytest.mark.parametrize("options", [["--jq", "."], ["--json", "number", "--jq", ".", "-t", "{{.number}}"]])
def test_pr_status_invalid_output_fails_locally(options, runner, mock_client):
    result = runner.invoke(main, ["pr", "status", "-R", "o/r", *options])
    assert result.exit_code != 0 and "--jq" in result.output
    assert not mock_client.mock_calls


def test_pr_recover_only_imports_text(tmp_path, runner, mock_client):
    saved = tmp_path / "saved.json"
    saved.write_text('{"Title":"Saved","Body":"Details","head":"wrong","draft":true}')
    result = runner.invoke(
        main, ["pr", "-R", "owner/repo", "create", "--recover", str(saved), "-B", "main", "-H", "feature", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "title": "Saved",
        "body": "Details",
        "base": "main",
        "head": "feature",
        "draft": False,
    }
    assert not mock_client.mock_calls


def test_pr_create_qualified_head_adds_fork_path(runner, mock_client):
    result = runner.invoke(
        main, ["pr", "create", "-R", "owner/repo", "-t", "title", "-B", "main", "-H", "fork:fix/one", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["fork_path"] == "fork/repo"
    assert not mock_client.mock_calls


def test_pr_edit_repeatable_flags_preserve_values(monkeypatch, runner, mock_client):
    edit = MagicMock(return_value={"number": 1})
    monkeypatch.setattr("gitcode_cli.commands.pr.PullRequestAdapter.edit_pr", edit)
    result = runner.invoke(main, ["pr", "edit", "1", "-R", "owner/repo", "-l", "one", "-l", "two"])
    assert result.exit_code == 0, result.output
    assert edit.call_args.kwargs["add_label"] == "one,two"
    assert not mock_client.mock_calls


def test_pr_create_editor_reads_title_and_body(monkeypatch, runner, mock_client):
    monkeypatch.setattr("click.edit", lambda: "First line\n\nDescription\n")
    result = runner.invoke(main, ["pr", "-R", "owner/repo", "create", "-e", "-B", "main", "-H", "feature", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["title"] == "First line"
    assert json.loads(result.output)["body"] == "Description"
    assert not mock_client.mock_calls


def test_pr_status_groups_are_projected(monkeypatch, runner, mock_client):
    monkeypatch.setattr("gitcode_cli.commands.pr.get_current_git_branch", lambda: "topic")
    mock_client.get.side_effect = [
        {"login": "alice"},
        [{"number": 4, "head": {"ref": "topic"}}],
        [{"number": 2, "body": "unselected"}],
        [{"number": 3}],
    ]
    result = runner.invoke(main, ["pr", "-R", "owner/repo", "status", "--json", "number"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "currentBranch": {"number": 4},
        "createdBy": [{"number": 2}],
        "needsReview": [{"number": 3}],
    }
    assert mock_client.get.call_args_list[-2].kwargs["params"]["author"] == "alice"
    assert mock_client.get.call_args.kwargs["params"]["reviewer"] == "alice"


def test_pr_diff_controls_and_color(runner, mock_client):
    mock_client.request.return_value = "+new\x1b[2J\n-old"
    args = ["pr", "diff", "4", "-R", "owner/repo"]
    result = runner.invoke(main, [*args, "--color", "always"])
    assert result.exit_code == 0 and "\x1b[32m" in result.output
    assert "\x1b[2J" not in result.output and "\\x1b[2J" in result.output
    raw = runner.invoke(main, [*args, "--allow-escape-sequences", "--color", "never"])
    assert raw.output == "+new\x1b[2J\n-old\n"


def test_pr_diff_web_opens_changed_files(monkeypatch, runner, mock_client):
    opened = []
    monkeypatch.setattr("gitcode_cli.commands.pr.open_in_browser", opened.append)
    result = runner.invoke(main, ["pr", "diff", "4", "-R", "owner/repo", "--web"])
    assert result.exit_code == 0 and opened == ["https://gitcode.com/owner/repo/pulls/4/files"]
    assert not mock_client.mock_calls


class TestPrList:
    def test_pr_list_default_renders_author_column(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "state": "open", "title": "First PR", "user": {"login": "alice"}},
        ]
        result = runner.invoke(main, ["pr", "list"])
        assert result.exit_code == 0
        assert "#1\topen\tFirst PR\talice" in result.output

    def test_pr_list_with_additional_compat_filters(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "state": "open", "title": "First PR"},
        ]
        result = runner.invoke(
            main,
            [
                "pr",
                "list",
                "-s",
                "open",
                "-A",
                "user",
                "-B",
                "master",
                "--assignee",
                "octocat",
                "--draft",
                "--head",
                "feature-branch",
                "-l",
                "bug",
                "-S",
                "search",
                "-L",
                "1",
            ],
        )
        assert result.exit_code == 0
        assert mock_client.get.call_args == call(
            "/repos/owner/repo/pulls",
            params={
                "state": "open",
                "author": "user",
                "base": "master",
                "assignee": "octocat",
                "draft": True,
                "head": "feature-branch",
                "labels": "bug",
                "search": "search",
                "page": 1,
                "per_page": 1,
            },
        )

    def test_pr_list_web_opens_pulls_page_without_fetch(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.pr.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["pr", "list", "--web"])
        assert result.exit_code == 0
        mock_client.get.assert_not_called()
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/pulls")

    def test_pr_list_repeated_labels_are_normalized(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "state": "open", "title": "First PR"},
        ]
        result = runner.invoke(main, ["pr", "list", "-l", "bug", "-l", "docs"])
        assert result.exit_code == 0
        assert mock_client.get.call_args == call(
            "/repos/owner/repo/pulls",
            params={
                "state": None,
                "author": None,
                "base": None,
                "assignee": None,
                "draft": None,
                "head": None,
                "labels": "bug,docs",
                "page": 1,
                "per_page": 30,
            },
        )

    def test_pr_list_rejects_value_for_draft_flag(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "list", "--draft", "true"])
        assert result.exit_code != 0
        assert "Got unexpected extra argument (true)" in result.output

    def test_pr_list_json(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "title": "First PR"},
        ]
        result = runner.invoke(main, ["pr", "list", "--json", "number,title"])
        assert result.exit_code == 0
        assert json.loads(result.output) == [{"number": 1, "title": "First PR"}]

    def test_pr_list_json_maps_ref_names_and_oids(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {
                "number": 1,
                "base": {"ref": "main", "sha": "aaa111base"},
                "head": {"ref": "feature", "sha": "bbb222head"},
            },
        ]
        result = runner.invoke(
            main,
            ["pr", "list", "--json", "number,baseRefName,headRefName,baseRefOid,headRefOid"],
        )
        assert result.exit_code == 0
        assert json.loads(result.output) == [
            {
                "number": 1,
                "baseRefName": "main",
                "headRefName": "feature",
                "baseRefOid": "aaa111base",
                "headRefOid": "bbb222head",
            }
        ]

    def test_pr_list_help_lists_ref_oid_fields(self, runner):
        result = runner.invoke(main, ["pr", "list", "--help"])
        assert result.exit_code == 0
        assert "baseRefOid" in result.output
        assert "headRefOid" in result.output

    def test_pr_list_json_includes_merged_at_alias(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "merged_at": "2026-05-28T16:00:00+08:00"},
        ]
        result = runner.invoke(main, ["pr", "list", "--json", "number,mergedAt"])
        assert result.exit_code == 0
        assert json.loads(result.output) == [{"number": 1, "mergedAt": "2026-05-28T16:00:00+08:00"}]

    def test_pr_list_search_merged_range_maps_to_api_filters(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "title": "In range", "merged_at": "2026-05-28T16:00:00+08:00"},
        ]
        result = runner.invoke(
            main,
            [
                "pr",
                "list",
                "--state",
                "all",
                "--search",
                "is:merged merged:2026-05-28T14:00:00+08:00..2026-05-28T20:00:00+08:00",
                "--limit",
                "100",
                "--json",
                "number,title,mergedAt",
            ],
        )
        assert result.exit_code == 0
        assert mock_client.get.call_args == call(
            "/repos/owner/repo/pulls",
            params={
                "state": "merged",
                "author": None,
                "base": None,
                "assignee": None,
                "draft": None,
                "head": None,
                "labels": None,
                "merged_after": "2026-05-28T14:00:00+08:00",
                "merged_before": "2026-05-28T20:00:00+08:00",
                "page": 1,
                "per_page": 100,
            },
        )
        assert json.loads(result.output)[0]["mergedAt"] == "2026-05-28T16:00:00+08:00"

    @pytest.mark.parametrize(
        ("search", "expected_search", "expected_params"),
        [
            ("is:open", None, {"state": "open"}),
            ("is:closed", None, {"state": "closed"}),
            ("is:merged", None, {"state": "merged"}),
            ("merged:2026-05-28", None, {"merged_after": "2026-05-28", "merged_before": "2026-05-28"}),
            ("merged:>2026-05-28", None, {"merged_after": "2026-05-28"}),
            ("merged:>=2026-05-28", None, {"merged_after": "2026-05-28"}),
            ("merged:<2026-05-28", None, {"merged_before": "2026-05-28"}),
            ("merged:<=2026-05-28", None, {"merged_before": "2026-05-28"}),
            (
                "merged:2026-05-01..2026-05-30",
                None,
                {"merged_after": "2026-05-01", "merged_before": "2026-05-30"},
            ),
            ("merged:2026-05-01..*", None, {"merged_after": "2026-05-01"}),
            ("merged:*..2026-05-30", None, {"merged_before": "2026-05-30"}),
            (
                "author:alice is:merged merged:2026-05-28",
                "author:alice",
                {"state": "merged", "merged_after": "2026-05-28", "merged_before": "2026-05-28"},
            ),
        ],
    )
    def test_pr_list_maps_gh_merged_search_qualifiers(
        self, runner, mock_client, mock_repo, search, expected_search, expected_params
    ):
        result = runner.invoke(main, ["pr", "list", "--search", search])
        assert result.exit_code == 0
        params = mock_client.get.call_args.kwargs["params"]
        assert params | expected_params == params
        assert params.get("search") == expected_search

    def test_pr_list_merged_search_preserves_explicit_state_without_is_merged(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "list", "--state", "all", "--search", "merged:>=2026-05-28"])
        assert result.exit_code == 0
        assert mock_client.get.call_args.kwargs["params"]["state"] == "all"
        assert mock_client.get.call_args.kwargs["params"]["merged_after"] == "2026-05-28"

    def test_pr_list_is_merged_search_overrides_state(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "list", "--state", "all", "--search", "is:merged"])
        assert result.exit_code == 0
        assert mock_client.get.call_args.kwargs["params"]["state"] == "merged"

    def test_pr_list_json_includes_api_merged_at_field(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "title": "First PR", "merged_at": "2026-05-28T12:00:00+08:00"},
        ]
        result = runner.invoke(main, ["pr", "list", "--json", "number,title,merged_at"])
        assert result.exit_code == 0
        assert json.loads(result.output)[0]["merged_at"] == "2026-05-28T12:00:00+08:00"

    def test_pr_list_template_with_json_uses_template(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "title": "First PR"},
            {"number": 2, "title": "Second PR"},
        ]
        result = runner.invoke(
            main,
            ["pr", "list", "--json", "number,title", "-t", "{{.number}} {{.title}}"],
        )
        assert result.exit_code == 0
        assert "1 First PR" in result.output
        assert "2 Second PR" in result.output
        assert '"number"' not in result.output

    def test_pr_list_alias_ls(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "state": "open", "title": "First PR"},
        ]
        result = runner.invoke(main, ["pr", "ls"])
        assert result.exit_code == 0
        assert "#1\topen\tFirst PR" in result.output

    def test_pr_list_help_shows_default_limit(self, runner):
        result = runner.invoke(main, ["pr", "list", "--help"])
        assert result.exit_code == 0
        assert "Maximum number of items to fetch." in result.output
        assert "[default:" in result.output

    def test_pr_view_renders_metadata_lines(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {
            "number": 42,
            "title": "Test PR",
            "state": "open",
            "body": "PR body",
            "user": {"login": "alice"},
            "head": {"label": "alice:feature"},
            "base": {"label": "owner:main"},
        }
        result = runner.invoke(main, ["pr", "view", "42"])
        assert result.exit_code == 0
        assert "Title:\tTest PR" in result.output
        assert "State:\topen" in result.output
        assert "Author:\talice" in result.output
        assert "Branch:\talice:feature -> owner:main" in result.output
        assert "Body:\nPR body" in result.output

    def test_pr_view_json_includes_closing_issue_references(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {"number": 42, "title": "Test PR"},
            [
                {
                    "number": "7",
                    "title": "Related issue",
                    "state": "closed",
                    "url": "https://api.gitcode.com/api/v5/repos/owner/repo/issues/7",
                    "html_url": "https://gitcode.com/owner/repo/issues/7",
                }
            ],
        ]

        result = runner.invoke(main, ["pr", "view", "42", "--json", "number,closingIssuesReferences"])

        assert result.exit_code == 0
        assert json.loads(result.output) == {
            "number": 42,
            "closingIssuesReferences": [
                {
                    "number": 7,
                    "title": "Related issue",
                    "state": "CLOSED",
                    "url": "https://gitcode.com/owner/repo/issues/7",
                }
            ],
        }
        assert mock_client.get.call_args_list == [
            call("/repos/owner/repo/pulls/42"),
            call("/repos/owner/repo/pulls/42/issues", params={"page": 1, "per_page": 100}),
        ]

    def test_pr_view_json_normalizes_advertised_fields_and_fetches_comments(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            {
                "number": 42,
                "title": "Test PR",
                "state": "merged",
                "body": "PR body",
                "user": {"id": "7", "login": "alice", "name": "Alice"},
                "assignees": [{"id": "8", "login": "bob", "name": "Bob"}],
                "base": {"ref": "main", "sha": "aaa111base"},
                "head": {"ref": "feature", "sha": "bbb222head"},
                "labels": [{"id": 1, "name": "bug", "color": "ff0000"}],
                "created_at": "2026-08-01T10:00:00+08:00",
                "updated_at": "2026-08-02T10:00:00+08:00",
                "merged_at": "2026-08-02T09:00:00+08:00",
                "url": "https://api.gitcode.com/api/v5/repos/owner/repo/pulls/42",
                "html_url": "https://gitcode.com/owner/repo/merge_requests/42",
            },
            [{"id": 9, "body": "Looks good", "user": {"login": "carol"}}],
        ]

        fields = (
            "author,assignees,baseRefName,baseRefOid,body,comments,createdAt,headRefName,headRefOid,labels,"
            "mergedAt,number,state,title,updatedAt,url"
        )
        result = runner.invoke(main, ["pr", "view", "42", "--json", fields])

        assert result.exit_code == 0
        assert json.loads(result.output) == {
            "author": {"id": "7", "is_bot": False, "login": "alice", "name": "Alice"},
            "assignees": [{"id": "8", "is_bot": False, "login": "bob", "name": "Bob"}],
            "baseRefName": "main",
            "baseRefOid": "aaa111base",
            "body": "PR body",
            "comments": [{"id": 9, "body": "Looks good", "user": {"login": "carol"}}],
            "createdAt": "2026-08-01T10:00:00+08:00",
            "headRefName": "feature",
            "headRefOid": "bbb222head",
            "labels": [{"id": 1, "name": "bug", "color": "ff0000"}],
            "mergedAt": "2026-08-02T09:00:00+08:00",
            "number": 42,
            "state": "MERGED",
            "title": "Test PR",
            "updatedAt": "2026-08-02T10:00:00+08:00",
            "url": "https://gitcode.com/owner/repo/merge_requests/42",
        }
        assert [request.args[0] for request in mock_client.get.call_args_list] == [
            "/repos/owner/repo/pulls/42",
            "/repos/owner/repo/pulls/42/comments",
        ]

    def test_pr_view_does_not_fetch_closing_issues_unless_requested(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": 42, "title": "Test PR"}

        result = runner.invoke(main, ["pr", "view", "42", "--json", "number"])

        assert result.exit_code == 0
        mock_client.get.assert_called_once_with("/repos/owner/repo/pulls/42")

    def test_pr_view_json_maps_ref_oids_for_same_branch_pr(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {
            "number": 76,
            "state": "open",
            "base": {"ref": "master", "sha": "43e5b9d1ec0f18fbe97cab721d194ab9d25919bb"},
            "head": {"ref": "master", "sha": "974db1ff6e10881fbdd3504ffec867c28a7b6bb1"},
        }

        result = runner.invoke(
            main,
            ["pr", "view", "76", "--json", "baseRefOid,headRefOid,baseRefName,headRefName,number,state"],
        )

        assert result.exit_code == 0
        assert json.loads(result.output) == {
            "baseRefOid": "43e5b9d1ec0f18fbe97cab721d194ab9d25919bb",
            "headRefOid": "974db1ff6e10881fbdd3504ffec867c28a7b6bb1",
            "baseRefName": "master",
            "headRefName": "master",
            "number": 76,
            "state": "OPEN",
        }

    def test_pr_view_json_treats_empty_ref_sha_as_missing(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {
            "number": 76,
            "base": {"ref": "master", "sha": ""},
            "head": {"ref": "feature"},
        }

        result = runner.invoke(main, ["pr", "view", "76", "--json", "baseRefOid,headRefOid"])

        assert result.exit_code == 0
        assert json.loads(result.output) == {"baseRefOid": None, "headRefOid": None}

    def test_pr_view_help_lists_closing_issue_references(self, runner):
        result = runner.invoke(main, ["pr", "view", "--help"])

        assert result.exit_code == 0
        assert "closingIssuesReferences" in result.output
        assert "baseRefOid" in result.output
        assert "headRefOid" in result.output

    def test_pr_view_without_identifier_uses_current_branch(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            [{"number": 42, "head": {"ref": "feature-branch"}, "title": "Branch PR"}],
            {"number": 42, "title": "Branch PR", "body": "Body text"},
        ]
        with patch(
            "gitcode_cli.commands.pr.resolve_pr_identifier_or_current_branch", return_value="feature-branch"
        ) as mock_resolver:
            result = runner.invoke(main, ["pr", "view"])
        assert result.exit_code == 0
        assert "#42 Branch PR" in result.output
        mock_resolver.assert_called_once_with(None)

    def test_pr_view_web(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.pr.open_in_browser") as mock_browser:
            mock_client.get.return_value = {
                "number": 42,
                "title": "Test PR",
                "body": "",
                "html_url": "https://example.com/42",
            }
            result = runner.invoke(main, ["pr", "view", "42", "-w"])
            assert result.exit_code == 0
            mock_browser.assert_called_once_with("https://example.com/42")

    def test_pr_view_branch(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            [{"number": 42, "head": {"ref": "feature-branch"}, "title": "Branch PR"}],
            {"number": 42, "title": "Branch PR", "body": "Body text"},
        ]
        result = runner.invoke(main, ["pr", "view", "feature-branch"])
        assert result.exit_code == 0
        assert "#42 Branch PR" in result.output


class TestPrCreate:
    def test_pr_create_help_documents_template_selection(self, runner):
        result = runner.invoke(main, ["pr", "create", "--help"])
        assert result.exit_code == 0
        assert "-T, --template" in result.output
        assert "Template file to use as the pull request body" in result.output

    def test_pr_create(self, runner, mock_client, mock_repo):
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "--body", "Body", "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert "https://example.com/42" in result.output
        assert mock_client.post.call_args.kwargs["json"]["title"] == "Test"
        assert mock_client.post.call_args.kwargs["json"]["body"] == "Body"
        assert mock_client.post.call_args.kwargs["json"]["base"] == "master"
        assert mock_client.post.call_args.kwargs["json"]["head"] == "feature"

    def test_pr_create_auto_detect(self, runner, mock_client, mock_repo):
        with (
            patch("gitcode_cli.commands.pr.get_current_git_branch", return_value="feature"),
            patch("gitcode_cli.commands.pr.get_default_base_branch", return_value="main"),
        ):
            result = runner.invoke(main, ["pr", "create", "--title", "Auto PR"])
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"]["head"] == "feature"
        assert mock_client.post.call_args.kwargs["json"]["base"] == "main"

    def test_pr_create_prompt_title(self, runner, mock_client, mock_repo):
        result = runner.invoke(
            main,
            ["pr", "create", "--base", "master", "--head", "feature"],
            input="My Title\n",
        )
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"]["title"] == "My Title"

    def test_pr_create_body_file(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "body.txt"
        body_file.write_text("file body content")
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "-F", str(body_file), "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"]["body"] == "file body content"

    def test_pr_create_template_file_sets_body(self, runner, mock_client, mock_repo, tmp_path):
        template_file = tmp_path / "pull_request.md"
        template_file.write_text("template body content")
        result = runner.invoke(
            main,
            [
                "pr",
                "create",
                "--title",
                "Test",
                "--template",
                str(template_file),
                "--base",
                "master",
                "--head",
                "feature",
            ],
        )
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"]["body"] == "template body content"

    def test_pr_create_template_short_flag_sets_body(self, runner, mock_client, mock_repo, tmp_path):
        template_file = tmp_path / "pull_request.md"
        template_file.write_text("template body content")
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "-T", str(template_file), "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"]["body"] == "template body content"

    def test_pr_create_template_rejects_other_body_sources(self, runner, mock_client, mock_repo, tmp_path):
        template_file = tmp_path / "pull_request.md"
        template_file.write_text("template body content")
        result = runner.invoke(
            main,
            [
                "pr",
                "create",
                "--title",
                "Test",
                "--template",
                str(template_file),
                "--body",
                "inline",
                "--base",
                "master",
                "--head",
                "feature",
            ],
        )
        assert result.exit_code != 0
        assert "--template cannot be used with --body" in result.output
        mock_client.post.assert_not_called()

    def test_pr_create_missing_template_file_returns_click_error(self, runner, mock_client, mock_repo, tmp_path):
        missing = tmp_path / "missing.md"
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "--template", str(missing), "--base", "master", "--head", "feature"],
        )
        assert result.exit_code != 0
        assert "Template file not found" in result.output
        mock_client.post.assert_not_called()

    def test_pr_create_uses_cli_compat_body_helper(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.pr.get_body_from_options", return_value="resolved body") as mock_body:
            result = runner.invoke(main, ["pr", "create", "--title", "Test", "--head", "feature", "--base", "main"])
        assert result.exit_code == 0
        assert mock_body.call_args == call(body=None, body_file=None, editor=False)
        assert mock_client.post.call_args.kwargs["json"]["body"] == "resolved body"

    def test_pr_create_editor_uses_body_helper_with_editor(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.pr.get_body_from_options", return_value="resolved body") as mock_body:
            result = runner.invoke(
                main, ["pr", "create", "--title", "Test", "--head", "feature", "--base", "main", "--editor"]
            )
        assert result.exit_code == 0
        assert mock_body.call_args == call(body=None, body_file=None, editor=True)
        assert mock_client.post.call_args.kwargs["json"]["body"] == "resolved body"

    def test_pr_create_dry_run_prints_normalized_payload_without_post(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"number": 1, "title": "v1"}]
        result = runner.invoke(
            main,
            [
                "pr",
                "create",
                "--title",
                "Test",
                "--body",
                "Body",
                "--base",
                "master",
                "--head",
                "feature",
                "--dry-run",
                "-l",
                "bug",
                "-l",
                "docs",
                "-r",
                "alice",
                "-r",
                "bob",
                "-a",
                "carol",
                "-a",
                "dave",
                "--milestone",
                "v1",
            ],
        )
        assert result.exit_code == 0
        mock_client.post.assert_not_called()
        assert '"title": "Test"' in result.output
        assert '"body": "Body"' in result.output
        assert '"base": "master"' in result.output
        assert '"head": "feature"' in result.output
        assert '"labels": "bug,docs"' in result.output
        assert json.loads(result.output)["people_operations"] == {
            "assignees": ["carol", "dave"],
            "approval_reviewers": ["alice", "bob"],
        }
        assert '"milestone_number": 1' in result.output

    def test_pr_create_repeatable_people_and_labels_are_normalized(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [
            [{"number": 1, "title": "v1"}],
            {"number": 42, "id": 1042, "assignees": [], "approval_reviewers": []},
            {
                "number": 42,
                "id": 1042,
                "assignees": [{"id": 3, "login": "carol"}, {"id": 4, "login": "dave"}],
                "approval_reviewers": [{"id": 1, "login": "alice"}, {"id": 2, "login": "bob"}],
                "milestone": {"number": 1},
                "html_url": "https://gitcode.com/owner/repo/pulls/42",
            },
        ]
        result = runner.invoke(
            main,
            [
                "pr",
                "create",
                "--title",
                "Test",
                "--body",
                "Body",
                "--base",
                "master",
                "--head",
                "feature",
                "-l",
                "bug",
                "-l",
                "docs",
                "-r",
                "alice",
                "-r",
                "bob",
                "-a",
                "carol",
                "-a",
                "dave",
                "--milestone",
                "v1",
            ],
        )
        assert result.exit_code == 0
        create = mock_client.post.call_args_list[0]
        assert create.kwargs["json"]["labels"] == "bug,docs"
        assert create.kwargs["json"]["milestone_number"] == 1
        assert "reviewers" not in create.kwargs["json"] and "assignees" not in create.kwargs["json"]
        assert mock_client.post.call_args_list[1:] == [
            call("/repos/owner/repo/pulls/42/assignees", json={"assignees": "carol,dave"}),
            call("/repos/owner/repo/pulls/42/reviewers", json={"reviewers": "alice,bob", "add": True}),
        ]

    def test_pr_create_alias_new(self, runner, mock_client, mock_repo):
        result = runner.invoke(
            main,
            ["pr", "new", "--title", "Test", "--body", "Body", "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert "https://example.com/42" in result.output

    def test_pr_create_web_opens_create_page_without_post(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.pr.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["pr", "create", "-w"])
        assert result.exit_code == 0
        mock_client.post.assert_not_called()
        mock_browser.assert_called_once_with("https://gitcode.com/owner/repo/pulls/new")


class TestPrClose:
    def test_pr_close(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"number": 42, "state": "closed", "head": {"ref": "feature"}}
        result = runner.invoke(main, ["pr", "close", "42"])
        assert result.exit_code == 0
        assert "Closed pull request #42" in result.output

    def test_pr_close_with_comment(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"number": 42, "state": "closed", "head": {"ref": "feature"}}
        mock_client.post.return_value = {"id": 1}
        result = runner.invoke(main, ["pr", "close", "42", "-c", "closing comment"])
        assert result.exit_code == 0
        assert "Closed pull request #42" in result.output
        post_calls = [c for c in mock_client.post.call_args_list if "comments" in c.args[0]]
        assert len(post_calls) == 1
        assert post_calls[0].kwargs["json"]["body"] == "closing comment"

    def test_pr_close_delete_branch(self, runner, mock_client, mock_repo, mock_pr_data):
        with (
            patch("gitcode_cli.pr_git._git", return_value=MagicMock(returncode=0)),
            patch("gitcode_cli.pr_git._git_source") as mock_run,
        ):
            mock_client.get.return_value = mock_pr_data
            mock_client.patch.return_value = {"number": 42, "state": "closed"}
            result = runner.invoke(main, ["pr", "close", "42", "-d"])
            assert result.exit_code == 0
            assert "Deleted remote branch feature-branch" in result.output
            assert "Closed pull request #42" in result.output
            mock_run.assert_called_with(
                PRHead("https://gitcode.com/owner/repo.git", "feature-branch", "a" * 40),
                "push",
                ":refs/heads/feature-branch",
                "--force-with-lease=refs/heads/feature-branch:" + "a" * 40,
            )

    def test_pr_close_delete_branch_help_mentions_remote_only(self, runner):
        result = runner.invoke(main, ["pr", "close", "--help"])
        assert result.exit_code == 0
        assert "Delete the remote branch after closing." in result.output
        assert "Delete the local and remote branch after closing." not in result.output

    def test_pr_close_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"iid": 42, "state": "closed", "head": {"ref": "feature"}}
        result = runner.invoke(main, ["pr", "close", "42"])
        assert result.exit_code == 0
        assert "Closed pull request #42" in result.output

    def test_pr_close_without_number_or_iid_in_response(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"state": "closed", "head": {"ref": "feature"}}
        result = runner.invoke(main, ["pr", "close", "42"])
        assert result.exit_code == 0
        assert "Closed pull request #42" in result.output


class TestPrMerge:
    @pytest.mark.parametrize("delete_branch", [False, True])
    @pytest.mark.parametrize(
        "response",
        [
            None,
            [],
            42,
            "Merged",
            {},
            {"message": "Merged"},
            *[
                {"merged": value, "message": "Merged"}
                for value in (False, None, 0, -1, 2, 1.0, "true", "false", "1", [], {})
            ],
        ],
    )
    def test_pr_merge_requires_explicit_success(self, runner, mock_client, mock_repo, response, delete_branch):
        mock_client.get.return_value = {"head": {"ref": "feature"}}
        mock_client.put.return_value = response
        args = ["--token", "synthetic-merge-token", "pr", "merge", "42"]
        if delete_branch:
            args.append("--delete-branch")

        with patch("gitcode_cli.pr_git.subprocess.run") as git:
            result = runner.invoke(main, args)

        assert result.exit_code == 1
        output = _output_text(result)
        assert "merge was not confirmed" in output
        assert "Verify its state before retrying" in output
        assert "no branch deletion was attempted" in output
        assert "Merged" not in output
        assert "Deleted remote branch" not in output
        assert "Traceback" not in output
        mock_client.get.assert_called_once_with("/repos/owner/repo/pulls/42")
        mock_client.put.assert_called_once_with("/repos/owner/repo/pulls/42/merge", json={"merge_method": "merge"})
        git.assert_not_called()

    @pytest.mark.parametrize("delete_branch", [False, True])
    @pytest.mark.parametrize("merged", [True, 1])
    def test_pr_merge_explicit_success_allows_cleanup(
        self, runner, mock_client, mock_repo, mock_pr_data, merged, delete_branch
    ):
        mock_client.get.return_value = mock_pr_data
        mock_client.put.return_value = {"merged": merged, "message": "Merged"}
        args = ["--token", "synthetic-merge-token", "pr", "merge", "42"]
        if delete_branch:
            args.append("--delete-branch")

        with (
            patch("gitcode_cli.pr_git._git", return_value=MagicMock(returncode=0)),
            patch("gitcode_cli.pr_git._git_source") as git,
        ):
            result = runner.invoke(main, args)

        assert result.exit_code == 0
        assert result.output.startswith("Merged\n")
        assert mock_client.put.call_count == 1
        if delete_branch:
            git.assert_called_with(
                PRHead("https://gitcode.com/owner/repo.git", "feature-branch", "a" * 40),
                "push",
                ":refs/heads/feature-branch",
                "--force-with-lease=refs/heads/feature-branch:" + "a" * 40,
            )
            assert "Deleted remote branch feature" in result.output
        else:
            git.assert_not_called()

    @pytest.mark.parametrize("message", [None, "", [], {"unexpected": "value"}])
    def test_pr_merge_success_has_safe_message_fallback(self, runner, mock_client, mock_repo, message):
        mock_client.put.return_value = {"merged": True, "message": message}

        result = runner.invoke(main, ["--token", "synthetic-merge-token", "pr", "merge", "42"])

        assert result.exit_code == 0
        assert result.output == "Merged pull request #42\n"
        assert mock_client.put.call_count == 1

    def test_pr_merge_success_without_message(self, runner, mock_client, mock_repo):
        mock_client.put.return_value = {"merged": True}

        result = runner.invoke(main, ["--token", "synthetic-merge-token", "pr", "merge", "42"])

        assert result.exit_code == 0
        assert result.output == "Merged pull request #42\n"

    @pytest.mark.parametrize("delete_branch", [False, True])
    @pytest.mark.parametrize("error", [APIError("Merge refused", 409), NetworkError("Synthetic timeout")])
    def test_pr_merge_exception_does_not_retry_or_delete(self, runner, mock_client, mock_repo, error, delete_branch):
        mock_client.get.return_value = {"head": {"ref": "feature"}}
        mock_client.put.side_effect = error
        args = ["--token", "synthetic-merge-token", "pr", "merge", "42"]
        if delete_branch:
            args.append("--delete-branch")

        with patch("gitcode_cli.pr_git.subprocess.run") as git:
            result = runner.invoke(main, args)

        assert result.exit_code == 1
        output = _output_text(result)
        assert str(error) in output
        assert "Merged" not in output
        assert "Deleted remote branch" not in output
        assert "Traceback" not in output
        assert mock_client.put.call_count == 1
        git.assert_not_called()

    def test_pr_merge(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42"])
        assert result.exit_code == 0
        assert "Merged" in result.output
        assert mock_client.put.call_args.kwargs["json"]["merge_method"] == "merge"

    def test_pr_merge_without_identifier_uses_current_branch(self, runner, mock_client, mock_repo):
        with patch(
            "gitcode_cli.commands.pr.resolve_pr_identifier_or_current_branch", return_value="42"
        ) as mock_resolver:
            result = runner.invoke(main, ["pr", "merge"])
        assert result.exit_code == 0
        assert "Merged" in result.output
        mock_resolver.assert_called_once_with(None)

    def test_pr_merge_squash(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42", "-s"])
        assert result.exit_code == 0
        assert "Merged" in result.output
        assert mock_client.put.call_args.kwargs["json"]["merge_method"] == "merge"
        assert mock_client.put.call_args.kwargs["json"]["squash"] is True

    def test_pr_merge_rebase(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42", "-r"])
        assert result.exit_code == 0
        assert "Merged" in result.output
        assert mock_client.put.call_args.kwargs["json"]["merge_method"] == "rebase"

    def test_pr_merge_rejects_mutually_exclusive_merge_flags(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42", "-m", "-s"])
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output.lower() or "only one" in result.output.lower()
        mock_client.put.assert_not_called()

    def test_pr_merge_rejects_all_three_merge_flags(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42", "-m", "-s", "-r"])
        assert result.exit_code != 0
        mock_client.put.assert_not_called()

    def test_pr_merge_rebase_error_shows_clean_message(self, runner, mock_client, mock_repo):
        from gitcode_cli.errors import APIError

        mock_client.get.return_value = {"number": 42, "state": "open"}
        mock_client.put.side_effect = APIError("this patch has already been applied", status_code=405)
        result = runner.invoke(main, ["pr", "merge", "42", "-r"])
        assert result.exit_code != 0
        assert "this patch has already been applied" in result.output
        assert "Traceback" not in result.output

    def test_pr_merge_body_subject_and_admin_map_to_merge_payload(self, runner, mock_client, mock_repo):
        result = runner.invoke(
            main,
            ["pr", "merge", "42", "--body", "Merge body", "--subject", "Merge subject", "--admin"],
        )
        assert result.exit_code == 0
        assert mock_client.put.call_args.kwargs["json"] == {
            "merge_method": "merge",
            "description": "Merge body",
            "title": "Merge subject",
            "force_merge": True,
        }

    def test_pr_merge_body_file_maps_to_description(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "merge-body.txt"
        body_file.write_text("file merge body")
        result = runner.invoke(main, ["pr", "merge", "42", "-F", str(body_file)])
        assert result.exit_code == 0
        assert mock_client.put.call_args.kwargs["json"]["description"] == "file merge body"

    def test_pr_merge_author_email_remains_unsupported(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42", "--author-email", "a@example.com"])
        assert result.exit_code != 0
        assert "GitCode merge API does not support --author-email." in result.output
        mock_client.put.assert_not_called()

    def test_pr_merge_auto_remains_unsupported(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "merge", "42", "--auto"])
        assert result.exit_code != 0
        assert "GitCode merge API does not support --auto." in result.output
        mock_client.put.assert_not_called()

    def test_pr_comment(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(main, ["pr", "comment", "42", "--body", "hi"])
        assert result.exit_code == 0
        assert result.output.strip() == "https://gitcode.com/owner/repo/merge_requests/42"

    @pytest.mark.parametrize(
        ("body_args", "stdin"),
        [(["--body", "Fixed"], None), (["--body-file", "-"], "Fixed"), ([], "Fixed\n")],
    )
    def test_pr_comment_reply(self, runner, mock_client, mock_repo, body_args, stdin):
        mock_client.post.return_value = {"id": "thread-123", "noteId": 456, "body": "Fixed"}

        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", "thread-123", *body_args], input=stdin)

        assert result.exit_code == 0, result.output
        assert result.output.rstrip().endswith("456")
        assert "thread-123" not in result.output
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/pulls/42/discussions/thread-123/comments", json={"body": "Fixed"}
        )
        mock_client.request.assert_not_called()
        mock_client.put.assert_not_called()

    @pytest.mark.parametrize("response", [None, {}, {"id": "thread-123"}, {"noteId": None}])
    def test_pr_comment_reply_without_note_id(self, runner, mock_client, mock_repo, response):
        mock_client.post.return_value = response

        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", "thread-123", "-b", "Fixed"])

        assert result.exit_code == 0, result.output
        assert result.output == "Reply posted.\n"
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/pulls/42/discussions/thread-123/comments", json={"body": "Fixed"}
        )

    def test_pr_comment_reply_trims_discussion_id(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"noteId": 456}

        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", "  thread-123 \t", "-b", "Fixed"])

        assert result.exit_code == 0, result.output
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/pulls/42/discussions/thread-123/comments", json={"body": "Fixed"}
        )

    @pytest.mark.parametrize("discussion_id", [".", "..", "a/b", "a?b", "a#b", "a\\b", "%2e%2e", "../other"])
    def test_pr_comment_reply_rejects_unsafe_discussion_id(self, runner, mock_client, mock_repo, discussion_id):
        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", discussion_id])

        assert result.exit_code == 2
        assert "--discussion-id must be a single path segment" in result.output
        assert "Body:" not in result.output
        mock_client.get.assert_not_called()
        mock_client.post.assert_not_called()
        mock_client.request.assert_not_called()

    @pytest.mark.parametrize(
        "args",
        [
            ["--path", "src/app.py"],
            ["--position", "0"],
            ["--line", "12"],
            ["--side", "LEFT"],
            ["--side", "RIGHT"],
            ["--commit-id", "abc"],
            ["--commit", "abc"],
            ["--web"],
        ],
    )
    def test_pr_comment_reply_rejects_conflicting_options(self, runner, mock_client, mock_repo, args):
        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", "thread-123", *args])

        assert result.exit_code == 2
        assert "--discussion-id cannot be used with" in result.output
        mock_client.get.assert_not_called()
        mock_client.request.assert_not_called()
        mock_client.post.assert_not_called()

    @pytest.mark.parametrize("discussion_id", ["", "   "])
    def test_pr_comment_reply_rejects_empty_discussion(self, runner, mock_client, mock_repo, discussion_id):
        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", discussion_id, "-b", "Fixed"])

        assert result.exit_code == 2
        assert "--discussion-id must not be empty" in result.output
        mock_client.post.assert_not_called()

    def test_pr_comment_reply_error_does_not_fall_back_to_new_comment(self, runner, mock_client, mock_repo):
        mock_client.post.side_effect = APIError("Discussion not found")

        result = runner.invoke(main, ["pr", "comment", "42", "--discussion-id", "thread-123", "-b", "Fixed"])

        assert result.exit_code != 0
        assert "Discussion not found" in result.output
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/pulls/42/discussions/thread-123/comments", json={"body": "Fixed"}
        )

    def test_pr_comment_maps_right_line_to_gitcode_position(self, runner, mock_client, mock_repo):
        mock_client.request.return_value = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,4 @@
 context
-old
+new
+added
"""
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(
            main,
            ["pr", "comment", "42", "--body", "hi", "--path", "src/app.py", "--line", "12"],
        )
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"] == {"body": "hi", "path": "src/app.py", "position": 12}

    def test_pr_comment_maps_left_line_to_gitcode_position(self, runner, mock_client, mock_repo):
        mock_client.request.return_value = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,3 @@
 context
-old
+new
 unchanged
"""
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(
            main,
            ["pr", "comment", "42", "--body", "hi", "--path", "src/app.py", "--line", "11", "--side", "LEFT"],
        )
        assert result.exit_code == 0
        assert mock_client.post.call_args.kwargs["json"] == {"body": "hi", "path": "src/app.py", "position": 11}

    @pytest.mark.parametrize("line,side", [(10, "RIGHT"), (186, "RIGHT"), (185, "LEFT"), (187, "right")])
    def test_pr_comment_preserves_absolute_line_across_hunks(self, runner, mock_client, mock_repo, line, side):
        mock_client.request.return_value = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -10 +10 @@
 context
@@ -184,3 +184,4 @@
 context
-old
+new
+added
 unchanged
"""
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(
            main,
            ["pr", "comment", "42", "--body", "hi", "--path", "src/app.py", "--line", str(line), "--side", side],
        )
        assert result.exit_code == 0, result.output
        mock_client.post.assert_called_once_with(
            "/repos/owner/repo/pulls/42/comments", json={"body": "hi", "path": "src/app.py", "position": line}
        )

    @pytest.mark.parametrize(
        "path,line,side,error",
        [
            ("missing.py", "10", "RIGHT", "was not found"),
            ("src/app.py", "9", "RIGHT", "is not in"),
            ("src/app.py", "11", "LEFT", "is not in"),
            ("src/app.py", "10", "INVALID", "--side must be LEFT or RIGHT"),
        ],
    )
    def test_pr_comment_rejects_invalid_line_coordinates(self, runner, mock_client, mock_repo, path, line, side, error):
        mock_client.request.return_value = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -10 +10,2 @@
 context
+added
"""
        result = runner.invoke(
            main,
            ["pr", "comment", "42", "--body", "hi", "--path", path, "--line", line, "--side", side],
        )
        assert result.exit_code != 0
        assert error in result.output
        mock_client.post.assert_not_called()

    @pytest.mark.parametrize("position", [0, 186])
    def test_pr_comment_passes_explicit_position_unchanged(self, runner, mock_client, mock_repo, position):
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(
            main,
            ["pr", "comment", "42", "--body", "hi", "--path", "src/app.py", "--position", str(position)],
        )
        assert result.exit_code == 0, result.output
        assert mock_client.post.call_args.kwargs["json"] == {"body": "hi", "path": "src/app.py", "position": position}
        mock_client.request.assert_not_called()

    def test_pr_comment_line_requires_path(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "comment", "42", "--body", "hi", "--line", "12"])
        assert result.exit_code != 0
        assert "--path is required when using --line" in result.output
        mock_client.request.assert_not_called()
        mock_client.post.assert_not_called()

    def test_pr_comment_rejects_commit_selection(self, runner, mock_client, mock_repo):
        result = runner.invoke(
            main,
            ["pr", "comment", "42", "--body", "hi", "--path", "src/app.py", "--line", "12", "--commit-id", "abc"],
        )
        assert result.exit_code != 0
        assert "do not support selecting a commit" in result.output
        mock_client.post.assert_not_called()

    def test_pr_comment_without_identifier_uses_current_branch(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"id": 123}
        with patch(
            "gitcode_cli.commands.pr.resolve_pr_identifier_or_current_branch", return_value="42"
        ) as mock_resolver:
            result = runner.invoke(main, ["pr", "comment", "--body", "hi"])
        assert result.exit_code == 0
        assert result.output.strip() == "https://gitcode.com/owner/repo/merge_requests/42"
        mock_resolver.assert_called_once_with(None)


class TestPrReview:
    def test_pr_review_approve_uses_requested_pr_number_when_review_response_lacks_number(
        self, runner, mock_client, mock_repo
    ):
        mock_client.post.return_value = {"id": 987, "body": "approved"}
        result = runner.invoke(main, ["pr", "review", "42", "--approve"])
        assert result.exit_code == 0
        assert "Reviewed pull request #42" in result.output

    def test_pr_review_without_identifier_uses_current_branch(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"id": 987, "body": "approved"}
        with patch(
            "gitcode_cli.commands.pr.resolve_pr_identifier_or_current_branch", return_value="42"
        ) as mock_resolver:
            result = runner.invoke(main, ["pr", "review", "--approve"])
        assert result.exit_code == 0
        assert "Reviewed pull request #42" in result.output
        mock_resolver.assert_called_once_with(None)

    def test_pr_review_comment_uses_comment_api(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(main, ["pr", "review", "42", "--comment", "--body", "Needs more tests"])
        assert result.exit_code == 0
        assert "Posted pull request comment 123" in result.output
        review_calls = [c for c in mock_client.post.call_args_list if "review" in c.args[0]]
        comment_calls = [c for c in mock_client.post.call_args_list if "comments" in c.args[0]]
        assert len(review_calls) == 0
        assert len(comment_calls) == 1
        assert comment_calls[0].kwargs["json"]["body"] == "Needs more tests"

    @pytest.mark.parametrize("body_args", [[], ["-b", "needs changes"], ["-F", "missing-file"]])
    def test_pr_review_request_changes_never_posts_comment_or_approval(self, runner, mock_client, mock_repo, body_args):
        result = runner.invoke(main, ["pr", "review", "42", "--request-changes", *body_args])
        assert result.exit_code == 1
        assert "No comment or review was posted" in result.output and "--comment" in result.output
        assert mock_client.mock_calls == []

    @pytest.mark.parametrize(
        ("flags", "reason"),
        [(["--match-head-commit", "abc"], "atomic expected-head"), (["--disable-auto"], "per-PR auto-merge")],
    )
    def test_pr_merge_unsupported_preconditions_make_no_requests(self, runner, mock_client, mock_repo, flags, reason):
        result = runner.invoke(main, ["pr", "merge", "42", *flags, "--delete-branch"])
        assert result.exit_code == 1 and reason in result.output
        assert mock_client.mock_calls == []

    def test_pr_review_requires_explicit_mode(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "review", "42"])
        assert result.exit_code != 0
        assert "Specify exactly one of --approve, --comment, or --request-changes." in result.output

    def test_pr_review_rejects_multiple_modes(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "review", "42", "--approve", "--comment"])
        assert result.exit_code != 0
        assert "Specify exactly one of --approve, --comment, or --request-changes." in result.output

    def test_pr_review_comment_requires_body(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "review", "42", "--comment"])
        assert result.exit_code != 0
        assert "Body is required when using --comment." in result.output

    def test_pr_review_comment_returns_zero_on_success(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(main, ["pr", "review", "42", "--comment", "--body", "Needs more tests"])
        assert result.exit_code == 0
        assert "Posted pull request comment 123" in result.output

    def test_pr_review_comment_supports_body_file(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "review.txt"
        body_file.write_text("Needs more tests from file")
        mock_client.post.return_value = {"id": 123}
        result = runner.invoke(main, ["pr", "review", "42", "--comment", "-F", str(body_file)])
        assert result.exit_code == 0
        comment_calls = [c for c in mock_client.post.call_args_list if "comments" in c.args[0]]
        assert comment_calls[0].kwargs["json"]["body"] == "Needs more tests from file"

    def test_pr_review_approve_rejects_body(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "review", "42", "--approve", "--body", "LGTM"])
        assert result.exit_code != 0
        assert "does not support gh-style approval review body" in result.output
        mock_client.post.assert_not_called()

    def test_pr_review_approve_rejects_body_file(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "review.txt"
        body_file.write_text("LGTM from file")
        result = runner.invoke(main, ["pr", "review", "42", "--approve", "-F", str(body_file)])
        assert result.exit_code != 0
        assert "does not support gh-style approval review body" in result.output
        mock_client.post.assert_not_called()


class TestPrReopen:
    def test_pr_reopen_posts_comment_after_state_update(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "reopen", "42", "--comment", "Ready for another review"])

        assert result.exit_code == 0, result.output
        assert mock_client.mock_calls == [
            call.patch("/repos/owner/repo/pulls/42", json={"state": "open"}),
            call.post("/repos/owner/repo/pulls/42/comments", json={"body": "Ready for another review"}),
        ]
        assert "Reopened pull request #42" in result.output

    def test_pr_reopen_failure_does_not_post_comment(self, runner, mock_client, mock_repo):
        mock_client.patch.side_effect = APIError("Cannot reopen", status_code=403)
        result = runner.invoke(main, ["pr", "reopen", "42", "--comment", "Retry"])

        assert result.exit_code == 1
        mock_client.post.assert_not_called()

    def test_pr_reopen_comment_failure_reports_partial_success(self, runner, mock_client, mock_repo):
        mock_client.post.side_effect = NetworkError("Connection lost")
        result = runner.invoke(main, ["pr", "reopen", "42", "--comment", "Retry"])

        assert result.exit_code == 1
        mock_client.patch.assert_called_once()
        assert "was reopened, but posting the comment failed" in result.output

    @pytest.mark.parametrize("comment", ["", " \n"])
    def test_pr_reopen_blank_comment_is_rejected_before_api(self, runner, mock_client, mock_repo, comment):
        result = runner.invoke(main, ["pr", "reopen", "42", "--comment", comment])

        assert result.exit_code == 2
        mock_client.patch.assert_not_called()
        mock_client.post.assert_not_called()

    def test_pr_reopen(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"number": 42}
        result = runner.invoke(main, ["pr", "reopen", "42"])
        assert result.exit_code == 0
        assert "Reopened pull request #42" in result.output

    def test_pr_reopen_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"iid": 42}
        result = runner.invoke(main, ["pr", "reopen", "42"])
        assert result.exit_code == 0
        assert "Reopened pull request #42" in result.output


class TestPrEdit:
    def test_pr_edit_help_marks_base_unsupported(self, runner):
        result = runner.invoke(main, ["pr", "edit", "--help"])

        assert result.exit_code == 0
        assert "Unsupported: GitCode does not allow changing a pull request's base branch." in result.output

    def test_pr_edit(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"number": 42}
        result = runner.invoke(main, ["pr", "edit", "42", "-t", "New"])
        assert result.exit_code == 0
        assert "Edited pull request #42" in result.output
        assert mock_client.patch.call_args.kwargs["json"]["title"] == "New"
        assert "base" not in mock_client.patch.call_args.kwargs["json"]

    @pytest.mark.parametrize("base_option", ["-B", "--base"])
    def test_pr_edit_rejects_unsupported_base_change(self, runner, mock_client, mock_repo, base_option):
        result = runner.invoke(main, ["pr", "edit", "42", base_option, "develop"])

        assert result.exit_code != 0
        assert "does not support changing the base branch" in result.output
        assert "-B/--base" in result.output
        mock_client.get.assert_not_called()
        mock_client.patch.assert_not_called()

    def test_pr_edit_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.patch.return_value = {"iid": 42}
        result = runner.invoke(main, ["pr", "edit", "42", "-t", "New"])
        assert result.exit_code == 0
        assert "Edited pull request #42" in result.output


class TestPrStatus:
    def test_pr_status_shows_single_approximation_section(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"number": 1, "state": "open", "title": "First PR"},
        ]
        result = runner.invoke(main, ["pr", "status"])
        assert result.exit_code == 0
        # Single header with GitCode approximation disclaimer
        assert "Open pull requests in owner/repo" in result.output
        assert "GitCode API approximation" in result.output
        assert "repository view, use --scope for personal status" in result.output
        # PR is listed once
        assert result.output.count("#1\topen\tFirst PR") == 1
        # Old misleading headings must NOT appear
        assert "Current branch" not in result.output
        assert "Created by you" not in result.output
        assert "Requesting your review" not in result.output

    def test_pr_status_empty_list(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = []
        result = runner.invoke(main, ["pr", "status"])
        assert result.exit_code == 0
        assert "No open pull requests" in result.output


class TestPrDiff:
    @pytest.mark.parametrize("failure", [APIError("Patch unavailable", 404), NetworkError("Unavailable")])
    def test_patch_errors_do_not_fall_back_to_diff(self, runner, mock_client, mock_repo, failure):
        mock_client.request.side_effect = failure

        result = runner.invoke(main, ["pr", "diff", "42", "--patch"])

        assert result.exit_code == 1
        mock_client.request.assert_called_once_with(
            "GET", "/repos/owner/repo/pulls/42/patch", accept="text/plain", response_format="text"
        )
        mock_client.get.assert_not_called()

    def test_patch_empty_response_does_not_add_a_newline(self, runner, mock_client, mock_repo):
        mock_client.request.return_value = None

        result = runner.invoke(main, ["pr", "diff", "42", "--patch"])

        assert result.exit_code == 0
        assert result.output == ""

    @pytest.mark.parametrize("count", [100, 101, 200])
    def test_name_only_lists_complete_collection_including_binary_and_renamed_files(
        self, runner, mock_client, mock_repo, count
    ):
        mock_client.get.return_value = [{"filename": f"src/file{i}.py"} for i in range(count - 3)] + [
            {"filename": "assets/image.png", "binary": True},
            {"new_path": "renamed file.txt", "old_path": "old.txt"},
            {"old_path": "deleted.txt", "deleted_file": True},
        ]
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only"])

        assert result.exit_code == 0, result.output
        assert result.output.splitlines() == [f"src/file{i}.py" for i in range(count - 3)] + [
            "assets/image.png",
            "renamed file.txt",
            "deleted.txt",
        ]
        mock_client.get.assert_called_once_with("/repos/owner/repo/pulls/42/files")
        mock_client.request.assert_not_called()

    def test_exclude_matches_displayed_path_or_basename_once_and_preserves_order(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [
            {"filename": "zeta.png", "binary": True},
            {"filename": "dir/sub/ci.yml"},
            {"path": "generated/file"},
            {"path": "generated/sub/file"},
            {"new_path": "renamed.md", "old_path": "old.yml"},
            {"new_path": "hidden.yml", "old_path": "previous.md"},
            {"filename": "literal.name", "new_path": "ignored.yml"},
            {"filename": "dir/FILE.YML"},
            {"old_path": "nested/deleted.yml", "deleted_file": True},
        ]
        result = runner.invoke(
            main, ["pr", "diff", "42", "--name-only", "-e", "*.yml", "--exclude=generated/*", "-e*.yml"]
        )
        assert result.exit_code == 0, result.output
        assert result.output.splitlines() == [
            "zeta.png",
            "generated/sub/file",
            "renamed.md",
            "literal.name",
            "dir/FILE.YML",
        ]
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    @pytest.mark.parametrize(
        ("pattern", "keep"),
        [
            ("*.txt", ["dir/sub/a"]),
            ("dir/**", ["a.txt", "dir/sub/a", "dir/sub/.b.txt"]),
            ("dir/*/a", ["a.txt", "dir/a.txt", "dir/sub/.b.txt", "dir/育.txt"]),
            ("育*.txt", ["a.txt", "dir/a.txt", "dir/sub/a", "dir/sub/.b.txt"]),
            ("dir/a", ["a.txt", "dir/a.txt", "dir/sub/a", "dir/sub/.b.txt", "dir/育.txt"]),
            ("a.txt", ["dir/sub/a", "dir/sub/.b.txt", "dir/育.txt"]),
            ("a**.txt", ["dir/sub/a", "dir/sub/.b.txt", "dir/育.txt"]),
            ("a.tx*.txt", ["a.txt", "dir/a.txt", "dir/sub/a", "dir/sub/.b.txt", "dir/育.txt"]),
            ("*x*.txt", ["a.txt", "dir/a.txt", "dir/sub/a", "dir/sub/.b.txt", "dir/育.txt"]),
            ("*", []),
        ],
    )
    def test_exclude_slash_not_recursive_and_empty_output(self, runner, mock_client, mock_repo, pattern, keep):
        names = ["a.txt", "dir/a.txt", "dir/sub/a", "dir/sub/.b.txt", "dir/育.txt"]
        mock_client.get.return_value = [{"filename": name} for name in names]
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", "-e", pattern])
        assert result.exit_code == 0, result.output
        assert result.output == "".join(name + "\n" for name in keep)
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    @pytest.mark.parametrize(
        ("pattern", "names", "keep"),
        [
            (
                "simplec?che.ts",
                ["modules/timeline/src/cache/simplecache.ts", "threadTraceCache.test.ts"],
                ["threadTraceCache.test.ts"],
            ),
            (
                "?.ts",
                ["d/育.ts", "d/🙂.ts", "e\u0301.ts", ".ts", "ab.ts", "Z.TS"],
                ["e\u0301.ts", ".ts", "ab.ts", "Z.TS"],
            ),
            ("??", ["🙂", "é", "e\u0301", "x/yz", "a/b"], ["🙂", "é", "a/b"]),
            ("d?f", ["d/f", "d-f", "d--f", "dir/d育f"], ["d/f", "d--f"]),
            ("src/?/*.ts", ["src/图/x.ts", "src//x.ts", "src/a/b/x.ts"], ["src//x.ts", "src/a/b/x.ts"]),
            ("?a*?b*?c", ["0a1b2c", "xa0b1b2c", "abc", "xa1bc"], ["abc", "xa1bc"]),
            ("*?+.*", ["a+.md", "dir/+.md", "dir/cX.md"], ["dir/+.md", "dir/cX.md"]),
        ],
    )
    def test_question_exclude_matches_one_non_separator_code_point(
        self, runner, mock_client, mock_repo, pattern, names, keep
    ):
        mock_client.get.return_value = [{"filename": name} for name in names]
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", "-e", pattern])
        assert result.exit_code == 0, result.output
        assert result.output.splitlines() == keep
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    @pytest.mark.parametrize(
        ("pattern", "names", "keep"),
        [
            (
                r"pages/\[id\].tsx",
                ["pages/[id].tsx", "pages/i.tsx", "sub/pages/[id].tsx"],
                ["pages/i.tsx", "sub/pages/[id].tsx"],
            ),
            (r"\[id].tsx", ["a/b/[id].tsx", "a/b/d.tsx", "[ID].tsx"], ["a/b/d.tsx", "[ID].tsx"]),
            (r"\*", ["*", "dir/*", "ab", "x*y"], ["ab", "x*y"]),
            (r"a\?b", ["dir/a?b", "a育b", "a/b", "ab"], ["a育b", "a/b", "ab"]),
            (r"*\**", ["a*b", "dir/*", "无星号", "a/b"], ["无星号", "a/b"]),
            (r"\**?\?", ["*x?", "*🙂?", "*?", "*a/b?"], ["*?", "*a/b?"]),
            (r"*\[*\]*", ["dir/x[y]z", "x]y[z", "[x", "x]"], ["x]y[z", "[x", "x]"]),
        ],
    )
    def test_exclude_literal_glob_metacharacters(self, runner, mock_client, mock_repo, pattern, names, keep):
        mock_client.get.return_value = [{"filename": name} for name in names]
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", "-e", pattern])
        assert result.exit_code == 0, result.output
        assert result.output.splitlines() == keep
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    def test_exclude_uses_go_basename_for_trailing_slashes(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = [{"filename": "nested/file.txt///"}, {"filename": "//"}, {"filename": "keep.py"}]

        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", "-e", "*.txt", "-e", "/"])

        assert result.exit_code == 0, result.output
        assert result.output == "keep.py\n"
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    def test_exclude_validates_every_row_before_output(self, mock_client, mock_repo):
        mock_client.get.return_value = [{"filename": "keep.md"}, {"path": "skip.py"}, {}]
        result = _cli_runner().invoke(main, ["pr", "diff", "42", "--name-only", "-e*.py"])
        assert result.exit_code == 1
        assert "no filename" in result.stderr
        assert result.stdout == ""
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (["-e*.md"], "requires --name-only"),
            (["--patch", "-e*.md"], "requires --name-only"),
            (["--name-only", "--patch", "-e*.md"], "cannot be used with --patch"),
        ]
        + [
            (["--name-only", "-e*.md", "--exclude", pattern], "Repeat the flag")
            for pattern in (
                "",
                "[ab]",
                "[",
                "?[ab]",
                r"\/",
                r"\a",
                r"\\",
                "tail\\",
                "a,b",
                '"a"',
                "a\nb",
                "\x7f",
                "synthetic-marker\x85",
                "synthetic-marker\x9b",
                "synthetic-marker\u202e",
            )
        ],
    )
    def test_exclude_invalid_before_resolution_or_reads(self, monkeypatch, mock_client, args, message):
        monkeypatch.setattr("gitcode_cli.commands.pr._resolve_pr_repo", lambda *_: pytest.fail("must not resolve repo"))
        result = _cli_runner().invoke(main, ["pr", "diff", *args])
        assert result.exit_code == 2
        assert message in result.stderr
        assert "synthetic-marker" not in result.stderr
        assert result.stdout == ""
        assert not mock_client.mock_calls

    def test_exclude_accepts_exact_count_and_utf8_size_limits(self, runner, mock_client, mock_repo):
        # 512 UTF-8 bytes in total; no path component exceeds 255 bytes.
        name = ("育" * 80 + "/") * 2 + "育" * 10
        mock_client.get.return_value = [{"filename": name}, {"filename": "keep.py"}]

        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", *["-e", "*.txt"] * 31, "--exclude", name])

        assert result.exit_code == 0, result.output
        assert result.output == "keep.py\n"
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    @pytest.mark.parametrize(
        ("options", "message"),
        [
            (["-e", "*.tmp"] * 33, "at most 32 --exclude patterns"),
            (["--exclude", "a" * 513], "at most 512 UTF-8 bytes"),
            (["--exclude", "育" * 171], "at most 512 UTF-8 bytes"),
            (["--exclude", "\udc80"], "must be valid UTF-8"),
        ],
    )
    def test_exclude_out_of_bounds_before_resolution_or_reads(self, monkeypatch, mock_client, options, message):
        monkeypatch.setattr("gitcode_cli.commands.pr._resolve_pr_repo", lambda *_: pytest.fail("must not resolve repo"))

        result = _cli_runner().invoke(main, ["pr", "diff", "--name-only", *options])

        assert result.exit_code == 2
        assert message in result.stderr
        assert result.stdout == ""
        assert not mock_client.mock_calls

    def test_exclude_adversarial_stars_do_not_backtrack(self, runner, mock_client, mock_repo):
        kept = "a" * 250
        mock_client.get.return_value = [{"filename": kept}, {"filename": kept + "b"}]

        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", "-e", "*a" * 100 + "*b*"])

        assert result.exit_code == 0, result.output
        assert result.output == kept + "\n"
        assert mock_client.mock_calls == [call.get("/repos/owner/repo/pulls/42/files")]

    def test_name_only_empty_files_has_no_output(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only"])

        assert result.exit_code == 0
        assert result.output == ""

    @pytest.mark.parametrize("files", [None, [{"filename": "valid.txt"}, {}], ["not a file"], [{"filename": 42}]])
    def test_name_only_invalid_response_fails_without_partial_names(self, runner, mock_client, mock_repo, files):
        mock_client.get.return_value = files
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only"])

        assert result.exit_code == 1
        assert "valid.txt" not in result.output
        mock_client.request.assert_not_called()

    def test_name_only_cannot_be_combined_with_patch(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "diff", "42", "--name-only", "--patch"])

        assert result.exit_code == 2
        mock_client.get.assert_not_called()
        mock_client.request.assert_not_called()

    def test_pr_diff(self, runner, mock_client, mock_repo):
        mock_client.request.return_value = "diff text"
        result = runner.invoke(main, ["pr", "diff", "42"])
        assert result.exit_code == 0
        assert "diff text" in result.output


class TestPrCheckout:
    @pytest.fixture
    def git(self, mock_client, mock_pr_data):
        mock_client.get.return_value = mock_pr_data
        with patch("gitcode_cli.pr_git._git") as git, patch("gitcode_cli.pr_git._git_source") as source:
            git.return_value = MagicMock(returncode=0, stdout="a" * 40)
            git.source = source
            yield git

    def test_detach_checkout_failure_is_wrapped(self, runner, mock_client, mock_repo, mock_pr_data):
        import subprocess

        mock_client.get.return_value = mock_pr_data
        with patch("gitcode_cli.pr_git.subprocess.run") as run, patch("gitcode_cli.pr_git._git_source"):
            run.side_effect = [MagicMock(returncode=0, stdout="a" * 40)] * 3 + [
                subprocess.CalledProcessError(1, ["git", "checkout"]),
            ]
            result = runner.invoke(main, ["pr", "checkout", "42", "--detach"])
        assert result.exit_code == 1
        assert "Git operation failed" in result.output

    def test_force_refuses_existing_unrelated_branch(self, runner, mock_client, mock_repo, git):
        git.side_effect = [git.return_value] * 4 + [MagicMock(stdout="origin\0refs/heads/other\n")]
        result = runner.invoke(main, ["pr", "checkout", "42", "--force"])

        assert result.exit_code == 1
        assert "does not track" in result.output
        assert not any(call.args[0] == "reset" for call in git.call_args_list)

    def test_force_reset_failure_is_wrapped(self, runner, mock_client, mock_repo, mock_pr_data):
        import subprocess

        mock_client.get.return_value = mock_pr_data
        with patch("gitcode_cli.pr_git.subprocess.run") as run, patch("gitcode_cli.pr_git._git_source"):
            run.side_effect = [MagicMock(returncode=0, stdout="a" * 40)] * 4 + [
                MagicMock(stdout="origin\0refs/heads/feature-branch\n"),
                MagicMock(stdout="https://gitcode.com/owner/repo.git\n"),
                MagicMock(),
                subprocess.CalledProcessError(1, ["git", "reset"]),
            ]
            result = runner.invoke(main, ["pr", "checkout", "42", "--force"])
        assert result.exit_code == 1
        assert "Git operation failed" in result.output
        assert "Checked out" not in result.output

    def test_pr_checkout(self, runner, mock_client, mock_repo, git):
        git.side_effect = [git.return_value] * 3 + [MagicMock(returncode=1), MagicMock(stdout=""), git.return_value]
        result = runner.invoke(main, ["pr", "checkout", "42"])
        assert result.exit_code == 0, result.output
        git.source.assert_called_once_with(
            PRHead("https://gitcode.com/owner/repo.git", "feature-branch", "a" * 40),
            "fetch",
            "refs/heads/feature-branch",
            "--no-tags",
        )
        git.assert_called_with("checkout", "-b", "feature-branch", "a" * 40, "--")

    def test_pr_checkout_existing_branch_at_expected_sha(self, runner, mock_client, mock_repo, git):
        result = runner.invoke(main, ["pr", "checkout", "42"])
        assert result.exit_code == 0, result.output
        git.assert_called_with("checkout", "feature-branch", "--")

    def test_pr_checkout_existing_branch_at_wrong_sha(self, runner, mock_client, mock_repo, git):
        git.side_effect = [git.return_value] * 3 + [MagicMock(returncode=0, stdout="b" * 40)]
        result = runner.invoke(main, ["pr", "checkout", "42"])
        assert result.exit_code != 0
        assert "already exists at another commit" in result.output

    def test_pr_checkout_custom_branch_existing_at_expected_sha(self, runner, mock_client, mock_repo, git):
        result = runner.invoke(main, ["pr", "checkout", "42", "-b", "my-local-feature"])
        assert result.exit_code == 0, result.output
        git.assert_called_with("checkout", "my-local-feature", "--")

    def test_pr_checkout_ignores_matching_tag_when_local_branch_does_not_exist(
        self, runner, mock_client, mock_repo, git
    ):
        git.side_effect = [git.return_value] * 3 + [MagicMock(returncode=1), MagicMock(stdout=""), git.return_value]
        result = runner.invoke(main, ["pr", "checkout", "42"])
        assert result.exit_code == 0, result.output
        git.assert_any_call("rev-parse", "--verify", "refs/heads/feature-branch", check=False)
        git.assert_called_with("checkout", "-b", "feature-branch", "a" * 40, "--")

    def test_pr_checkout_existing_branch_checkout_failure_is_wrapped(
        self, runner, mock_client, mock_repo, mock_pr_data
    ):
        import subprocess

        mock_client.get.return_value = mock_pr_data
        with patch("gitcode_cli.pr_git.subprocess.run") as run, patch("gitcode_cli.pr_git._git_source"):
            run.side_effect = [MagicMock(returncode=0, stdout="a" * 40)] * 4 + [
                subprocess.CalledProcessError(1, ["git", "checkout", "feature-branch"]),
            ]
            result = runner.invoke(main, ["pr", "checkout", "42"])
        assert result.exit_code != 0
        assert "Git operation failed" in result.output


class TestPrReady:
    def test_pr_ready(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [{"number": 42, "draft": True}, {"number": 42, "draft": False}]
        mock_client.patch.return_value = {"number": 42}
        result = runner.invoke(main, ["pr", "ready", "42"])
        assert result.exit_code == 0
        assert "Marked pull request #42 as ready for review" in result.output

    def test_pr_ready_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [{"draft": True}, {"draft": False}]
        mock_client.patch.return_value = {"iid": 42}
        result = runner.invoke(main, ["pr", "ready", "42"])
        assert result.exit_code == 0
        assert "Marked pull request #42 as ready for review" in result.output

    def test_pr_ready_undo_without_number_in_response(self, runner, mock_client, mock_repo):
        mock_client.get.side_effect = [{"draft": False}, {"draft": True}]
        mock_client.patch.return_value = {"iid": 42}
        result = runner.invoke(main, ["pr", "ready", "42", "--undo"])
        assert result.exit_code == 0
        assert "Converted pull request #42 to draft" in result.output


class TestPrCreateEdgeCases:
    def test_create_no_head_detect_fails(self, runner, mock_client, mock_repo, monkeypatch):
        from gitcode_cli import commands

        monkeypatch.setattr(commands.pr, "get_current_git_branch", lambda: None)
        result = runner.invoke(main, ["pr", "create", "-t", "T", "-B", "master"])
        assert result.exit_code != 0
        assert "Unable to detect current branch" in result.output

    def test_create_web(self, runner, mock_client, mock_repo):
        with patch("gitcode_cli.commands.pr.open_in_browser") as mock_browser:
            result = runner.invoke(main, ["pr", "create", "-t", "T", "-B", "master", "-H", "feature", "-w"])
            assert result.exit_code == 0
            mock_browser.assert_called_once()

    def test_pr_create_rejects_body_and_body_file_together(self, runner, mock_client, mock_repo, tmp_path):
        body_file = tmp_path / "body.txt"
        body_file.write_text("file body")
        result = runner.invoke(
            main,
            [
                "pr",
                "create",
                "-t",
                "Test",
                "-b",
                "inline body",
                "-F",
                str(body_file),
                "--base",
                "master",
                "--head",
                "feature",
            ],
        )
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output.lower()
        mock_client.post.assert_not_called()


class TestPrCloseEdgeCases:
    def test_close_delete_branch_no_ref(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": 42, "head": {}}
        mock_client.patch.return_value = {"number": 42, "state": "closed", "head": {}}
        with patch("gitcode_cli.pr_git.subprocess.run") as mock_run:
            result = runner.invoke(main, ["pr", "close", "42", "-d"])
            assert result.exit_code == 1
            assert "PR closed, but branch deletion was not confirmed" in result.output
            mock_run.assert_not_called()

    def test_close_delete_branch_git_fails(self, runner, mock_client, mock_repo, mock_pr_data):
        mock_client.get.return_value = mock_pr_data
        mock_client.patch.return_value = {"number": 42, "state": "closed"}
        with patch("gitcode_cli.pr_git.subprocess.run") as mock_run:
            mock_run.side_effect = OSError("git failed")
            result = runner.invoke(main, ["pr", "close", "42", "-d"])
            assert result.exit_code == 1
            assert "PR closed, but branch deletion was not confirmed" in result.output

    def test_close_delete_branch_fetches_pr_before_close(self, runner, mock_client, mock_repo, mock_pr_data):
        """When close response lacks head.ref, we should have fetched it beforehand."""
        mock_client.get.return_value = mock_pr_data
        mock_client.patch.return_value = {"number": 42, "state": "closed", "head": {}}
        with (
            patch("gitcode_cli.pr_git._git", return_value=MagicMock(returncode=0)),
            patch("gitcode_cli.pr_git._git_source") as mock_run,
        ):
            result = runner.invoke(main, ["pr", "close", "42", "-d"])
            assert result.exit_code == 0
            assert "Deleted remote branch feature" in result.output
            mock_run.assert_called_with(
                PRHead("https://gitcode.com/owner/repo.git", "feature-branch", "a" * 40),
                "push",
                ":refs/heads/feature-branch",
                "--force-with-lease=refs/heads/feature-branch:" + "a" * 40,
            )


class TestPrReviewEdgeCases:
    def test_review_no_mode(self, runner, mock_client, mock_repo):
        result = runner.invoke(main, ["pr", "review", "42"])
        assert result.exit_code != 0
        assert "Specify exactly one of --approve, --comment, or --request-changes." in result.output


class TestPrCheckoutEdgeCases:
    def test_checkout_no_head_ref(self, runner, mock_client, mock_repo):
        mock_client.get.return_value = {"number": 42, "head": {}}
        result = runner.invoke(main, ["pr", "checkout", "42"])
        assert result.exit_code != 0
        assert "Unable to verify PR source repository" in result.output

    def test_checkout_git_fails(self, runner, mock_client, mock_repo, mock_pr_data):
        import subprocess

        mock_client.get.return_value = mock_pr_data
        with patch("gitcode_cli.pr_git.subprocess.run") as mock_run:
            mock_run.side_effect = subprocess.CalledProcessError(1, ["git", "fetch"])
            result = runner.invoke(main, ["pr", "checkout", "42"])
            assert result.exit_code != 0
            assert "Git operation failed" in result.output


class TestPrCreateMissingHtmlUrl:
    def test_pr_create_missing_html_url_falls_back_to_url(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"number": 42, "url": "https://api.example.com/42", "title": "Test"}
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "--body", "Body", "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert "https://api.example.com/42" in result.output

    def test_pr_create_missing_html_url_and_url_falls_back_to_number(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"number": 42, "title": "Test"}
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "--body", "Body", "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert result.output.strip() == "https://gitcode.com/owner/repo/merge_requests/42"

    def test_pr_create_with_html_url_unchanged(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"number": 42, "html_url": "https://example.com/42", "title": "Test"}
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "--body", "Body", "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert "https://example.com/42" in result.output

    def test_pr_create_missing_all_url_fields_falls_back_to_generic_message(self, runner, mock_client, mock_repo):
        mock_client.post.return_value = {"title": "Test"}
        result = runner.invoke(
            main,
            ["pr", "create", "--title", "Test", "--body", "Body", "--base", "master", "--head", "feature"],
        )
        assert result.exit_code == 0
        assert "Created pull request" in result.output


class TestPrAudit:
    @pytest.fixture
    def runner(self):
        return _cli_runner()

    def _wire_audit_client(self, mock_client, pulls_by_number: dict):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return [
                    {
                        "number": number,
                        "title": payload["detail"].get("title"),
                        "added_lines": payload["detail"].get("added_lines"),
                        "removed_lines": payload["detail"].get("removed_lines"),
                        "milestone": payload["detail"].get("milestone"),
                        "body": payload["detail"].get("body"),
                        "labels": payload["detail"].get("labels"),
                    }
                    for number, payload in pulls_by_number.items()
                ]
            for number, payload in pulls_by_number.items():
                if path == f"/repos/owner/repo/pulls/{number}":
                    return payload["detail"]
                if path == f"/repos/owner/repo/pulls/{number}/issues":
                    return payload.get("issues", [])
                if path == f"/repos/owner/repo/pulls/{number}/comments":
                    return payload.get("comments", [])
                if path == f"/repos/owner/repo/pulls/{number}/files":
                    return payload.get("files", [])
            return []

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

    def test_pr_audit_prints_failure_reasons(self, runner, mock_client, mock_repo):
        self._wire_audit_client(
            mock_client,
            {
                1028: {
                    "detail": {
                        "number": 1028,
                        "title": "Add thread state",
                        "milestone": {"title": "MindStudio 26.2.0"},
                        "labels": [],
                        "body": "",
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [{"number": 533}],
                    "comments": [],
                    "files": [{"filename": "src/main.py", "additions": 400, "deletions": 96}],
                }
            },
        )

        result = runner.invoke(main, ["pr", "audit", "1028"])

        assert result.exit_code == 0
        assert "FAIL\t#1028\tloc 496\tAdd thread state" in result.output
        assert "R3: loc 496 > 100, no diff_comment, and no test-path files" in result.output

    def test_pr_audit_json_includes_reasons_and_failed_rules(self, runner, mock_client, mock_repo):
        self._wire_audit_client(
            mock_client,
            {
                1094: {
                    "detail": {
                        "number": 1094,
                        "title": "Fix memory snapshot",
                        "milestone": None,
                        "labels": [],
                        "body": "Fixes #481",
                        "html_url": "https://gitcode.com/owner/repo/merge_requests/1094",
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [],
                    "comments": [],
                    "files": [{"filename": "tests/foo_test.py", "additions": 300, "deletions": 112}],
                }
            },
        )

        result = runner.invoke(main, ["pr", "audit", "1094", "--json", "number,verdict,failedRules,reasons"])

        assert result.exit_code == 0
        payload = json.loads(result.output)
        assert payload == {
            "number": 1094,
            "verdict": "FAIL",
            "failedRules": ["R1"],
            "reasons": ["R1: no milestone and no officially linked issues"],
        }

    def test_pr_audit_only_fail_and_fail_exit(self, runner, mock_client, mock_repo):
        self._wire_audit_client(
            mock_client,
            {
                1: {
                    "detail": {
                        "number": 1,
                        "title": "Healthy",
                        "milestone": {"title": "m"},
                        "labels": [],
                        "body": "",
                        "added_lines": 10,
                        "removed_lines": 2,
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [],
                    "comments": [],
                    "files": [],
                },
                2: {
                    "detail": {
                        "number": 2,
                        "title": "Unlinked",
                        "milestone": None,
                        "labels": [],
                        "body": "",
                        "added_lines": 3,
                        "removed_lines": 1,
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [],
                    "comments": [],
                    "files": [],
                },
            },
        )

        result = runner.invoke(main, ["pr", "audit", "--only-fail", "--fail-exit"])

        assert result.exit_code == 1
        assert "#2" in result.output
        assert "R1: no milestone and no officially linked issues" in result.output
        assert "#1" not in result.output

    def test_pr_audit_only_fail_hides_passing_identifier(self, runner, mock_client, mock_repo):
        self._wire_audit_client(
            mock_client,
            {
                1: {
                    "detail": {
                        "number": 1,
                        "title": "Healthy",
                        "milestone": {"title": "m"},
                        "labels": [],
                        "body": "",
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [],
                    "comments": [],
                    "files": [{"filename": "src/main.py", "additions": 10, "deletions": 2}],
                }
            },
        )

        result = runner.invoke(main, ["pr", "audit", "1", "--only-fail"])

        assert result.exit_code == 0
        assert result.output == ""

    def test_pr_audit_accepts_merge_request_url(self, runner, mock_client, mock_repo):
        self._wire_audit_client(
            mock_client,
            {
                1028: {
                    "detail": {
                        "number": 1028,
                        "title": "Add thread state",
                        "milestone": {"title": "MindStudio 26.2.0"},
                        "labels": [],
                        "body": "",
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [{"number": 533}],
                    "comments": [],
                    "files": [{"filename": "src/main.py", "additions": 400, "deletions": 96}],
                }
            },
        )

        result = runner.invoke(main, ["pr", "audit", "https://gitcode.com/owner/repo/merge_requests/1028"])

        assert result.exit_code == 0
        assert "FAIL\t#1028\tloc 496\tAdd thread state" in result.output

    def test_pr_audit_rejects_inverted_thresholds(self, runner, mock_repo):
        result = runner.invoke(main, ["pr", "audit", "--th1", "200", "--th2", "50"])
        assert result.exit_code != 0
        assert "--th1 must be less than or equal to --th2" in _output_text(result)

    def test_pr_audit_rejects_empty_minutes_keyword(self, runner, mock_repo):
        result = runner.invoke(main, ["pr", "audit", "--minutes-keyword", ""])
        assert result.exit_code != 0
        assert "--minutes-keyword must not be empty" in _output_text(result)

    def test_pr_audit_list_isolates_per_pr_api_errors(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return [
                    {
                        "number": 1,
                        "title": "Healthy",
                        "added_lines": 10,
                        "removed_lines": 2,
                        "milestone": {"title": "m"},
                    },
                    {"number": 2, "title": "Rate limited", "added_lines": 4, "removed_lines": 1},
                    {
                        "number": 3,
                        "title": "Also healthy",
                        "added_lines": 8,
                        "removed_lines": 0,
                        "milestone": {"title": "m"},
                    },
                ]
            if path == "/repos/owner/repo/pulls/2":
                raise APIError("rate limited", 429)
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return {
                    "number": 1,
                    "title": "Healthy",
                    "milestone": {"title": "m"},
                    "body": "",
                    "labels": [],
                    "mergeable_state": {"resolve_discussion_passed": True},
                }
            if path == "/repos/owner/repo/pulls/3":
                return {
                    "number": 3,
                    "title": "Also healthy",
                    "milestone": {"title": "m"},
                    "body": "",
                    "labels": [],
                    "mergeable_state": {"resolve_discussion_passed": True},
                }
            return []

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit", "--fail-exit"])

        assert result.exit_code == 1
        assert "PASS\t#1\tloc 12\tHealthy" in result.output
        assert "FAIL\t#2\tloc unknown\tRate limited" in result.output
        assert "audit error: rate limited" in result.output
        assert "PASS\t#3\tloc 8\tAlso healthy" in result.output

    def _list_three_prs(self):
        return [
            {
                "number": 1,
                "title": "Healthy",
                "added_lines": 10,
                "removed_lines": 2,
                "milestone": {"title": "m"},
            },
            {"number": 2, "title": "Broken", "added_lines": 4, "removed_lines": 1},
            {
                "number": 3,
                "title": "Also healthy",
                "added_lines": 8,
                "removed_lines": 0,
                "milestone": {"title": "m"},
            },
        ]

    def _healthy_detail(self, number: int, title: str) -> dict:
        return {
            "number": number,
            "title": title,
            "milestone": {"title": "m"},
            "body": "",
            "labels": [],
            "mergeable_state": {"resolve_discussion_passed": True},
        }

    def test_pr_audit_list_isolates_network_errors(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/2":
                raise NetworkError("Connection failed")
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return self._healthy_detail(1, "Healthy")
            if path == "/repos/owner/repo/pulls/3":
                return self._healthy_detail(3, "Also healthy")
            return []

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit"])

        assert result.exit_code == 0
        assert "PASS\t#1\tloc 12\tHealthy" in result.output
        assert "FAIL\t#2\tloc unknown\tBroken" in result.output
        assert "audit error: Connection failed" in result.output
        assert "PASS\t#3\tloc 8\tAlso healthy" in result.output
        assert "aborted" not in _stderr_text(result)

    def test_pr_audit_list_network_error_fail_exit(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/2":
                raise NetworkError("Connection failed")
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return self._healthy_detail(1, "Healthy")
            if path == "/repos/owner/repo/pulls/3":
                return self._healthy_detail(3, "Also healthy")
            return []

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit", "--fail-exit"])

        assert result.exit_code == 1
        assert "PASS\t#1\tloc 12\tHealthy" in result.output
        assert "FAIL\t#2\tloc unknown\tBroken" in result.output
        assert "audit error: Connection failed" in result.output
        assert "PASS\t#3\tloc 8\tAlso healthy" in result.output
        assert "aborted" not in _stderr_text(result)

    def test_pr_audit_list_isolates_paginate_errors(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/2/comments":
                raise APIError("Unexpected pagination response", 200)
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path.endswith("/pulls/1"):
                return self._healthy_detail(1, "Healthy")
            if path.endswith("/pulls/2"):
                return self._healthy_detail(2, "Broken")
            if path.endswith("/pulls/3"):
                return self._healthy_detail(3, "Also healthy")
            return []

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit"])

        assert result.exit_code == 0
        assert "PASS\t#1" in result.output
        assert "audit error: Unexpected pagination response" in result.output
        assert "PASS\t#3" in result.output

    def test_pr_audit_list_aborts_on_401_with_json_only_fail(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/2":
                raise APIError("Authentication failed", 401)
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return self._healthy_detail(1, "Healthy")
            raise AssertionError(f"unexpected get {path}")

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit", "--only-fail", "--json", "number,verdict,reasons"])

        assert result.exit_code == 1
        assert json.loads(result.stdout) == [
            {"number": 2, "verdict": "FAIL", "reasons": ["audit error: Authentication failed"]},
        ]
        assert "aborted audit at #2: 1 of 3 pull requests not audited" in _stderr_text(result)
        assert "Authentication failed" in _stderr_text(result)

    def test_pr_audit_list_aborts_on_401(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/2":
                raise APIError("Authentication failed", 401)
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return self._healthy_detail(1, "Healthy")
            raise AssertionError(f"unexpected get {path}")

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit"])

        assert result.exit_code == 1
        assert "PASS\t#1\tloc 12\tHealthy" in result.output
        assert "FAIL\t#2\tloc unknown\tBroken" in result.output
        assert "audit error: Authentication failed" in result.output
        assert "#3" not in result.output
        assert "aborted audit at #2: 1 of 3 pull requests not audited" in _stderr_text(result)
        assert "Authentication failed" in _stderr_text(result)

    def test_pr_audit_list_aborts_on_401_for_last_item(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/3":
                raise APIError("Authentication failed", 401)
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return self._healthy_detail(1, "Healthy")
            if path == "/repos/owner/repo/pulls/2":
                return self._healthy_detail(2, "Broken")
            raise AssertionError(f"unexpected get {path}")

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit"])

        assert result.exit_code == 1
        assert "PASS\t#1\tloc 12\tHealthy" in result.output
        assert "PASS\t#2" in result.output
        assert "FAIL\t#3\tloc unknown\tAlso healthy" in result.output
        assert "aborted audit at #3: Authentication failed" in _stderr_text(result)
        assert "not audited" not in _stderr_text(result)
        assert "0 of" not in _stderr_text(result)

    def test_pr_audit_list_isolates_403(self, runner, mock_client, mock_repo):
        def fake_get(path, params=None):
            if path == "/repos/owner/repo/pulls":
                return self._list_three_prs()
            if path == "/repos/owner/repo/pulls/2":
                raise APIError("forbidden", 403)
            if path.endswith("/issues") or path.endswith("/comments") or path.endswith("/files"):
                return []
            if path == "/repos/owner/repo/pulls/1":
                return self._healthy_detail(1, "Healthy")
            if path == "/repos/owner/repo/pulls/3":
                return self._healthy_detail(3, "Also healthy")
            return []

        mock_client.get.side_effect = fake_get
        mock_client.request.return_value = ""

        result = runner.invoke(main, ["pr", "audit"])

        assert result.exit_code == 0
        assert "PASS\t#1" in result.output
        assert "audit error: forbidden" in result.output
        assert "PASS\t#3" in result.output
        assert "aborted" not in _stderr_text(result)

    def test_pr_audit_strips_minutes_keyword(self, runner, mock_client, mock_repo):
        self._wire_audit_client(
            mock_client,
            {
                1: {
                    "detail": {
                        "number": 1,
                        "title": "Huge",
                        "milestone": {"title": "m"},
                        "labels": [],
                        "body": "评审纪要: ok",
                        "mergeable_state": {"resolve_discussion_passed": True},
                    },
                    "issues": [],
                    "comments": [],
                    "files": [{"filename": "tests/foo_test.py", "additions": 2000, "deletions": 20}],
                }
            },
        )

        result = runner.invoke(main, ["pr", "audit", "1", "--minutes-keyword", " 评审纪要 "])

        assert result.exit_code == 0
        assert "PASS\t#1" in result.output

    def test_pr_audit_help_lists_reason_fields(self, runner):
        result = runner.invoke(main, ["pr", "audit", "--help"])
        assert result.exit_code == 0
        assert "reasons" in result.output
        assert "failedRules" in result.output
        assert "R1-R4" in result.output
        assert "401" in result.output
        assert "regardless of this flag" in result.output
        assert "other than HTTP 401" in result.output
        assert "--fail-exit" in result.output
