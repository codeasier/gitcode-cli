from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def mock_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("gitcode_cli.commands.issue.resolve_repo", lambda x=None: ("owner", "repo"))


@pytest.fixture
def mock_app_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock()
    monkeypatch.setattr("gitcode_cli.context.AppContext.client", lambda self: client)
    return client


class TestIssueCommandAdapterBoundary:
    def test_issue_list_delegates_to_adapter(
        self, runner: CliRunner, mock_repo: None, mock_app_client: MagicMock
    ) -> None:
        adapter = MagicMock()
        adapter.list_issues.return_value = [{"number": "1", "state": "open", "title": "First"}]

        issue_service_ctor = MagicMock()
        issue_adapter_ctor = MagicMock(return_value=adapter)

        with (
            pytest.MonkeyPatch.context() as mp,
        ):
            mp.setattr("gitcode_cli.commands.issue.IssueService", issue_service_ctor)
            mp.setattr("gitcode_cli.commands.issue.IssueAdapter", issue_adapter_ctor)
            result = runner.invoke(
                main,
                ["issue", "list", "-s", "open", "-l", "bug", "-A", "alice", "-L", "5"],
            )

        assert result.exit_code == 0
        issue_service_ctor.assert_called_once_with(mock_app_client)
        issue_adapter_ctor.assert_called_once()
        assert issue_adapter_ctor.call_args.args[0] is issue_service_ctor.return_value
        assert issue_adapter_ctor.call_args.args[1].__class__.__name__ == "UserService"
        adapter.list_issues.assert_called_once_with(
            "owner",
            "repo",
            state="open",
            labels=("bug",),
            author="alice",
            assignee=None,
            milestone=None,
            mention=None,
            search=None,
            limit=5,
        )

    def test_issue_create_delegates_to_adapter(
        self, runner: CliRunner, mock_repo: None, mock_app_client: MagicMock
    ) -> None:
        adapter = MagicMock()
        adapter.create_issue.return_value = {"html_url": "https://example.com/issues/42"}

        issue_service_ctor = MagicMock()
        issue_adapter_ctor = MagicMock(return_value=adapter)
        user_service_ctor = MagicMock()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("gitcode_cli.commands.issue.IssueService", issue_service_ctor)
            mp.setattr("gitcode_cli.commands.issue.IssueAdapter", issue_adapter_ctor)
            mp.setattr("gitcode_cli.commands.issue.UserService", user_service_ctor)
            result = runner.invoke(
                main,
                ["issue", "create", "-t", "Bug", "-b", "Body", "-l", "bug", "-m", "v1.0"],
            )

        assert result.exit_code == 0
        issue_service_ctor.assert_called_once_with(mock_app_client)
        user_service_ctor.assert_called_once_with(issue_service_ctor.return_value.client)
        issue_adapter_ctor.assert_called_once_with(issue_service_ctor.return_value, user_service_ctor.return_value)
        adapter.create_issue.assert_called_once_with(
            "owner",
            "repo",
            title="Bug",
            body="Body",
            assignee=None,
            labels=("bug",),
            milestone="v1.0",
        )

    def test_issue_close_delegates_to_adapter(
        self, runner: CliRunner, mock_repo: None, mock_app_client: MagicMock
    ) -> None:
        adapter = MagicMock()
        adapter.close_issue.return_value = type("Result", (), {"message": "closed", "item": {"number": "42"}})()

        issue_service_ctor = MagicMock()
        issue_adapter_ctor = MagicMock(return_value=adapter)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("gitcode_cli.commands.issue.IssueService", issue_service_ctor)
            mp.setattr("gitcode_cli.commands.issue.IssueAdapter", issue_adapter_ctor)
            result = runner.invoke(
                main,
                ["issue", "close", "42", "-c", "done"],
            )

        assert result.exit_code == 0
        issue_service_ctor.assert_called_once_with(mock_app_client)
        issue_adapter_ctor.assert_called_once_with(issue_service_ctor.return_value)
        adapter.close_issue.assert_called_once_with(
            "owner",
            "repo",
            "42",
            comment="done",
            reason=None,
        )

    def test_issue_close_rejects_reason_before_constructing_services(
        self, runner: CliRunner, mock_repo: None, mock_app_client: MagicMock
    ) -> None:
        adapter = MagicMock()
        adapter.close_issue.return_value = type(
            "Result",
            (),
            {"message": "closed", "item": {"number": "42", "title": "Bug title"}},
        )()

        issue_service_ctor = MagicMock()
        issue_adapter_ctor = MagicMock(return_value=adapter)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("gitcode_cli.commands.issue.IssueService", issue_service_ctor)
            mp.setattr("gitcode_cli.commands.issue.IssueAdapter", issue_adapter_ctor)
            result = runner.invoke(main, ["issue", "close", "42", "-r", "not planned"])

        assert result.exit_code == 1
        assert "no verified GitCode API contract for closing reasons" in result.output
        issue_service_ctor.assert_not_called()
        issue_adapter_ctor.assert_not_called()
        adapter.close_issue.assert_not_called()

    def test_issue_develop_validates_issue_before_using_base(
        self, runner: CliRunner, mock_repo: None, mock_app_client: MagicMock
    ) -> None:
        service = MagicMock()
        issue_service_ctor = MagicMock(return_value=service)
        issue_adapter_ctor = MagicMock()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("gitcode_cli.commands.issue.IssueService", issue_service_ctor)
            mp.setattr("gitcode_cli.commands.issue.IssueAdapter", issue_adapter_ctor)
            result = runner.invoke(main, ["issue", "develop", "42", "--base", "main"])

        assert result.exit_code != 0
        assert "did not confirm the requested issue" in result.output
        issue_service_ctor.assert_called_once_with(mock_app_client)
        service.get.assert_called_once_with("owner", "repo", "42")
        issue_adapter_ctor.assert_not_called()

    def test_issue_develop_validates_issue_before_using_name(
        self, runner: CliRunner, mock_repo: None, mock_app_client: MagicMock
    ) -> None:
        service = MagicMock()
        issue_service_ctor = MagicMock(return_value=service)
        issue_adapter_ctor = MagicMock()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("gitcode_cli.commands.issue.IssueService", issue_service_ctor)
            mp.setattr("gitcode_cli.commands.issue.IssueAdapter", issue_adapter_ctor)
            result = runner.invoke(main, ["issue", "develop", "42", "--name", "feature"])

        assert result.exit_code != 0
        assert "did not confirm the requested issue" in result.output
        issue_service_ctor.assert_called_once_with(mock_app_client)
        service.get.assert_called_once_with("owner", "repo", "42")
        issue_adapter_ctor.assert_not_called()
