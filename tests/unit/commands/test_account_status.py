"""Account status: synthetic authenticated responses, no checkout."""

from unittest.mock import Mock, call

import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.personal_pr_status import PersonalPR
from gitcode_cli.services import status


@pytest.fixture
def snapshot(monkeypatch, tmp_config_dir):
    monkeypatch.delenv("GC_TOKEN", raising=False)
    issue = {"state": "open", "number": "3", "title": "Fix", "repository": {"full_name": "team / app"}}
    pages = [[issue], *({"total": 0, "list": []} for _ in range(3))]
    read = Mock(side_effect=lambda *_: (pages.pop(0), {}, None))
    pulls = Mock(side_effect=[(None, [PersonalPR("team/lib", 4, "Test")]), (None, [PersonalPR("other/r", 2, "Read")])])
    monkeypatch.setattr(status, "bounded_json_response", read)
    monkeypatch.setattr(status, "personal_status", pulls)
    return pages, read, pulls


def invoke(*args):
    return CliRunner().invoke(main, ["--token", "fake-auth", "status", *args])


def test_status_groups_and_readonly_queries(snapshot):
    pages, read, pulls = snapshot
    pages[1] = {"total": 1, "list": [{"type": "mention", "unread": True, "content": "alert\nfake-auth\x1b"}]}
    pages[2] = {
        "total": 1,
        "list": [{"type": "issue", "unread": True, "content": "comment", "repository": {"full_name": "team/app"}}],
    }
    result = invoke()
    assert result.exit_code == 0, result.output
    for text in ("team/app #3 Fix", "team/lib #4 Test", "other/r #2 Read", "alert [REDACTED]", "team/app comment"):
        assert text in result.output
    assert "fake-auth" not in result.output
    assert pulls.call_args_list == [call("fake-auth", scope, None) for scope in ("assigned_to_me", "need_my_review")]
    assert [c.args[1] for c in read.call_args_list] == ["/user/issues", *["/notifications"] * 3]
    assert read.call_args_list[0].args[2]["filter"] == "assigned"
    for req, kind in zip(read.call_args_list[1:], ["mention", "issue", "pull_request"]):
        assert req.args[2] == {"state": "unread", "type": kind, "page": "1", "per_page": "100"}


def test_status_filters_after_loading(snapshot):
    result = invoke("-o", "Team", "-e", "team/lib,team/api", "--exclude", "another/example")
    assert result.exit_code == 0, result.output
    assert "team/app #3" in result.output
    assert "team/lib" not in result.output and "other/r" not in result.output


@pytest.mark.parametrize("args", [["-o", "a/b"], ["-e", "repo"], ["--exclude", "a/b,"]])
def test_invalid_status_filters_and_missing_auth_do_not_read(snapshot, args):
    _, read, pulls = snapshot
    assert invoke(*args).exit_code != 0
    assert CliRunner().invoke(main, ["status"]).exit_code == 1
    read.assert_not_called()
    pulls.assert_not_called()


def test_status_failure_does_not_print_earlier_groups(snapshot):
    pages, _, _ = snapshot
    pages[-1] = {"total": 1, "list": []}
    result = invoke()
    assert result.exit_code == 1
    assert "Invalid account notification" in result.output
    assert "team/app" not in result.output


def test_status_help(snapshot):
    result = invoke("--help")
    assert result.exit_code == 0
    assert "--org" in result.output and "--exclude" in result.output and "unread" in result.output
