"""Offline wire contracts for bounded repository searches and scoped detail lookups."""

import base64
import json
from inspect import signature
from unittest.mock import Mock

import httpx
import pytest
from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.commands import _search_repository, search
from gitcode_cli.repo_read_file import _blob_sha
from gitcode_cli.services import search_repository

HEAD = "a" * 40
TOKEN = "synthetic-test-credential"
BASE = "/api/v5/repos/team/app/"


@pytest.fixture
def wire(monkeypatch, tmp_config_dir):
    calls = []
    replies = []

    def send(self, request, **kwargs):
        assert request.method == "GET" and request.url.host == "api.gitcode.com"
        calls.append((request.url.path, dict(request.url.params)))
        if not request.url.path.startswith("/api/v5/search"):
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            assert TOKEN not in str(request.url)
        assert replies, f"Unexpected read {request.url.path}"
        return httpx.Response(200, json=replies.pop(0), request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    runner = CliRunner(**({"mix_stderr": False} if "mix_stderr" in signature(CliRunner).parameters else {}))
    return calls, replies, lambda *args: runner.invoke(main, ["--token", TOKEN, "search", *args])


def _blob(path, raw):
    return {
        "path": path,
        "name": path.split("/")[-1],
        "type": "file",
        "sha": _blob_sha(raw),
        "encoding": "base64",
        "content": base64.b64encode(raw).decode(),
        "size": len(raw),
    }


def _entry(path, raw=b"text", mode="100644"):
    return {
        "path": path,
        "name": path.split("/")[-1],
        "type": "tree" if mode == "040000" else "blob",
        "mode": mode,
        "sha": _blob_sha(raw),
    }


@pytest.mark.parametrize("command", ["code", "commits"])
def test_explicit_repository_required_before_any_read(wire, command):
    calls, _, invoke = wire
    for args in ([], ["-R", ""], ["-R", "github.com/o/r"], ["-R", "o/r", "-R", "o/other"], ["-R", "../x"]):
        assert invoke(command, "q", *args).exit_code != 0
    help_result = invoke(command, "--help")
    assert help_result.exit_code == 0 and "--repo" in help_result.output and "pages" in help_result.output
    assert not calls


def test_code_pins_tree_and_contents_and_skips_symlinks(wire):
    calls, replies, invoke = wire
    raw = b"ignored\nNeedle synthetic-test-credential"
    replies.extend(
        [
            [{"sha": HEAD}],
            {"tree": [_entry("link.py", mode="120000"), _entry("src", mode="040000")]},
            {"tree": [_entry("src/a.py", raw), _entry("src/b.txt")]},
            _blob("src/a.py", raw),
        ]
    )
    result = invoke("code", "needle", "-R", "team/app", "--extension", "py", "--json", "path,textMatches,url")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [
        {
            "path": "src/a.py",
            "textMatches": [{"fragment": "Needle [REDACTED]"}],
            "url": f"https://gitcode.com/team/app/blob/{HEAD}/src/a.py",
        }
    ]
    assert calls == [
        (BASE + "commits", {"page": "1", "per_page": "1"}),
        (BASE + "git/trees/" + HEAD, {"page": "1", "per_page": "100"}),
        (BASE + "git/trees/" + HEAD, {"page": "1", "per_page": "100", "file_path": "src"}),
        (BASE + "contents/src/a.py", {"ref": HEAD}),
    ]


def test_code_path_only_tree_budget(wire, monkeypatch):
    calls, replies, invoke = wire
    monkeypatch.setattr(search_repository, "TREE_PAGES", 1)
    replies.extend([[{"sha": HEAD}], {"tree": [_entry("main.py"), _entry("src", mode="040000")]}])
    result = invoke("code", "main", "--match", "path", "-R", "team/app", "--json", "path")
    assert json.loads(result.stdout) == [{"path": "main.py"}]
    assert len(calls) == 2 and "tree scan truncated" in result.stderr


def test_code_language_verified_size_and_web(wire, monkeypatch):
    calls, replies, invoke = wire
    browser = Mock()
    monkeypatch.setattr(_search_repository, "open_in_browser", browser)
    small = b"q" * 1023
    large = b"q" * 1024
    replies.extend(
        [
            [{"sha": HEAD}],
            {"tree": [_entry("skip.js"), _entry("small.py", small), _entry("a #1.py", large), _entry("last.py")]},
            _blob("small.py", small),
            _blob("a #1.py", large),
        ]
    )
    result = invoke(
        "code", "q", "-R", "team/app", "--language", "Python", "--size", ">=1", "--owner", "someone,TEAM", "-w"
    )
    assert result.exit_code == 0, result.output
    browser.assert_called_once_with(f"https://gitcode.com/team/app/blob/{HEAD}/a%20%231.py")
    assert len(calls) == 4


def test_path_size_reads_only_candidate_blobs(wire):
    calls, replies, invoke = wire
    raw = b"\x00" * 1024
    replies.extend([[{"sha": HEAD}], {"tree": [_entry("skip"), _entry("hit", raw)]}, _blob("hit", raw)])
    result = invoke("code", "hit", "-R", "team/app", "--match", "path", "--size", "1", "--json", "path")
    assert json.loads(result.stdout) == [{"path": "hit"}]
    assert len(calls) == 3


@pytest.mark.parametrize("command", ["code", "commits"])
def test_repository_owner_mismatch_and_web_json_conflict_do_not_read(wire, command):
    calls, _, invoke = wire
    result = invoke(command, "q", "-R", "team/app", "--owner", "other", "--json", "sha")
    assert json.loads(result.stdout) == []
    assert invoke(command, "q", "-R", "team/app", "--web", "--json", "sha").exit_code == 2
    assert not calls


def test_commit_tree_visibility_and_web_use_verified_identity(wire, monkeypatch):
    calls, replies, invoke = wire
    browser = Mock()
    monkeypatch.setattr(_search_repository, "open_in_browser", browser)
    replies.extend(
        [
            {"full_name": "team/app", "public": True},
            [
                {"sha": "b" * 40, "commit": {"message": "x", "tree": {"sha": "d" * 40}}},
                {"sha": HEAD, "commit": {"message": "x"}, "html_url": "https://untrusted.invalid"},
            ],
            {"sha": HEAD, "commit": {"tree": {"sha": "c" * 40}}},
        ]
    )
    result = invoke("commits", "-R", "team/app", "--tree", "CCCC", "--owner", "Team", "--visibility", "public", "-w")
    assert result.exit_code == 0, result.output
    assert len(calls) == 3 and calls[-1][0] == BASE + "commits/" + HEAD
    browser.assert_called_once_with(f"https://gitcode.com/team/app/commit/{HEAD}")


def test_commit_unknown_visibility_or_tree_fails_closed(wire):
    calls, replies, invoke = wire
    replies.append({"full_name": "team/app", "private": False})
    assert invoke("commits", "-R", "team/app", "--visibility", "public").exit_code == 1
    assert len(calls) == 1
    replies.extend([[{"sha": HEAD, "commit": {"message": "x"}}], {"sha": HEAD, "commit": {}}])
    result = invoke("commits", "-R", "team/app", "--tree", "abcd")
    assert result.exit_code == 1 and "commit.tree.sha" in result.stderr and not result.stdout


def test_commit_tree_detail_request_budget(wire):
    calls, replies, invoke = wire
    rows = [{"sha": f"{i:040x}", "commit": {"message": "x"}} for i in range(11)]
    replies.append(rows)
    replies.extend({"sha": row["sha"], "commit": {"tree": {"sha": HEAD}}} for row in rows[:10])
    result = invoke("commits", "-R", "team/app", "--tree", "bbbb")
    assert result.exit_code == 1 and "10 commit-detail" in result.stderr and not result.stdout
    assert len(calls) == 11


def test_skip_binary_and_large_files_and_stop_at_budget(wire):
    calls, replies, invoke = wire
    entries = [_entry(str(i), b"\0") for i in range(31)]
    replies.extend([[{"sha": HEAD}], {"tree": entries}, {**_blob("0", b"x"), "size": 1024**2 + 1}])
    replies.extend(_blob(str(i), b"\0") for i in range(1, 30))
    result = invoke("code", "needle", "-R", "team/app", "--json", "path")
    assert result.exit_code == 0 and json.loads(result.stdout) == []
    assert len(calls) == 32 and "truncated" in result.stderr
    assert "binary" in result.stderr and "size limits" in result.stderr


def test_inconsistent_blob_aborts_without_partial_output(wire):
    _, replies, invoke = wire
    replies.extend([[{"sha": HEAD}], {"tree": [_entry("a"), _entry("b")]}, _blob("a", b"text"), _blob("b", b"wrong")])
    result = invoke("code", "text", "-R", "team/app")
    assert result.exit_code == 1 and not result.stdout and "pinned tree" in result.stderr


def test_commit_paging_sort_and_truncation(wire, monkeypatch):
    calls, replies, invoke = wire
    monkeypatch.setattr(search_repository, "COMMIT_SIZE", 1)
    monkeypatch.setattr(search_repository, "COMMIT_PAGES", 2)
    for day, sha in ((2, HEAD), (1, "b" * 40)):
        replies.append(
            [
                {
                    "sha": sha,
                    "commit": {"author": {"date": f"2026-01-0{day}T12:00:00Z"}, "message": "Fix bug"},
                    "author": {"login": "me"},
                    "parents": [{"sha": "c" * 40}, {"sha": "d" * 40}],
                }
            ]
        )
    result = invoke(
        "commits",
        "fix",
        "-R",
        "team/app",
        "--author",
        "me",
        "--merge",
        "--parent",
        "cccc",
        "--author-date",
        ">=2026-01-01",
        "--sort",
        "author-date",
        "--order",
        "asc",
        "--json",
        "sha",
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"sha": "b" * 40}, {"sha": HEAD}]
    assert "truncated" in result.stderr
    assert calls == [
        (BASE + "commits", {"page": "1", "per_page": "1"}),
        (BASE + "commits", {"page": "2", "per_page": "1", "sha": HEAD}),
    ]


def test_issue_detail_filters_skip_foreign_hits_and_stop_at_limit(wire):
    calls, replies, invoke = wire
    rows = [
        {"id": i, "number": str(i), "repository": {"full_name": path}, "body": "cc @alice"}
        for i, path in enumerate(("other/lib", "team/app", "team/app"))
    ]
    replies.extend(
        [
            rows,
            {
                "number": "1",
                "user": {"login": "bob"},
                "assignee": {"login": "alice"},
                "milestone": {"title": "v1"},
                "finished_at": "2026-02-01",
            },
        ]
    )
    result = invoke(
        "issues",
        "cc",
        "-R",
        "team/app",
        "--author",
        "bob",
        "--assignee",
        "alice",
        "--milestone",
        "v1",
        "--mentions",
        "alice",
        "--closed",
        ">=2026-01-01",
        "-L",
        "1",
        "--json",
        "number,author,closedAt",
    )
    assert result.exit_code == 0, result.output
    (row,) = json.loads(result.stdout)
    assert row["number"] == 1 and row["author"]["login"] == "bob" and row["closedAt"] == "2026-02-01"
    assert len(calls) == 2 and calls[1][0] == BASE + "issues/1"


def test_no_keyword_issue_search_uses_explicit_repository_list(wire):
    calls, replies, invoke = wire
    replies.append(
        [
            {
                "number": "11",
                "user": {"login": "alice"},
                "repository": {"full_name": "team/app"},
                "milestone": None,
                "assignee": None,
            }
        ]
    )
    result = invoke(
        "issues", "-R", "team/app", "--author", "alice", "--no-assignee", "--no-milestone", "--json", "number"
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"number": 11}]
    assert calls == [
        (BASE + "issues", {"page": "1", "per_page": "50", "state": "all", "sort": "created", "direction": "desc"})
    ]


def test_missing_repository_details_and_conflicts_are_rejected(wire):
    calls, replies, invoke = wire
    assert invoke("issues", "q", "--author", "alice").exit_code == 2
    assert invoke("prs", "q", "--draft").exit_code == 2
    assert invoke("prs", "-R", "team/app", "--no-assignee", "--assignee", "bob").exit_code == 2
    assert not calls
    replies.extend([_prs(), {"number": 2}])
    result = invoke("prs", "q", "-R", "team/app", "--no-milestone")
    assert result.exit_code == 1 and "Cannot verify" in result.stderr and not result.stdout


def test_detail_budget_never_prints_partial_results(wire):
    calls, replies, invoke = wire
    replies.append([{"id": n, "number": n, "repository": {"full_name": "team/app"}} for n in range(1, 32)])
    replies.extend({"number": n, "user": {"login": "other"}} for n in range(1, 31))
    result = invoke("issues", "q", "-R", "team/app", "--author", "me")
    assert result.exit_code == 1 and "30-detail" in result.stderr and not result.stdout
    assert len(calls) == 31


def _prs():
    return {
        "page_num": 1,
        "page_size": 10,
        "page_count": 1,
        "total": 1,
        "content": [{"id": "a", "iid": 2, "path_with_namespace": "team/app", "title": "q"}],
    }


def test_pr_draft_and_repo_detail(wire):
    calls, replies, invoke = wire
    replies.extend([_prs(), {"full_name": "team/app", "language": "Go"}, {"number": 2, "draft": True, "assignees": []}])
    result = invoke("prs", "q", "-R", "team/app", "--draft", "--no-assignee", "--language", "go", "--json", "isDraft")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [{"isDraft": True}]
    assert calls[-1][0] == BASE + "pulls/2"


def test_pr_reply_commenter_and_involves(wire):
    calls, replies, invoke = wire
    replies.extend(
        [
            _prs(),
            {"number": 2, "user": {"login": "creator"}, "assignees": []},
            [{"id": 3, "user": {"login": "a"}, "reply": [{"id": 4, "user": {"login": "b"}, "body": "@carol."}]}],
        ]
    )
    result = invoke("prs", "q", "-R", "team/app", "--commenter", "B", "--involves", "carol", "--json", "number")
    assert json.loads(result.stdout) == [{"number": 2}]
    assert calls[-1] == (BASE + "pulls/2/comments", {"page": "1", "per_page": "50"})


def test_involves_author_avoids_comments_and_commenter_needs_scope(wire):
    calls, replies, invoke = wire
    assert invoke("issues", "q", "--commenter", "b").exit_code == 2
    assert invoke("issues", "q", "--involves", "@me", "-R", "team/app").exit_code == 2
    assert not calls
    replies.append([{"number": "3", "repository": {"full_name": "team/app"}, "user": {"login": "Bob"}}])
    result = invoke("issues", "-R", "team/app", "--involves", "bob", "--json", "number")
    assert json.loads(result.stdout) == [{"number": 3}]
    assert len(calls) == 1


def test_commenter_two_page_budget_fails_without_partial_results(wire):
    calls, replies, invoke = wire
    replies.append([{"number": str(i), "repository": {"full_name": "team/app"}} for i in (1, 2)])
    replies.append([{"id": 1, "user": {"login": "b"}}])
    for start in (0, 50):
        replies.append([{"id": i, "user": {"login": "other"}} for i in range(start, start + 50)])
    result = invoke("issues", "-R", "team/app", "--commenter", "b", "--json", "number")
    assert result.exit_code == 1 and "2 comment pages" in result.stderr and not result.stdout
    assert len(calls) == 4 and calls[-1] == (BASE + "issues/2/comments", {"page": "2", "per_page": "50"})


def test_include_prs_and_project_labels(wire):
    _, replies, invoke = wire
    replies.extend([[{"id": 1, "number": "1"}], _prs()])
    result = invoke("issues", "q", "--include-prs", "--json", "isPullRequest")
    assert json.loads(result.stdout) == [{"isPullRequest": False}, {"isPullRequest": True}]
    replies.extend(
        [[{"id": 1, "full_name": "team/app"}], {"full_name": "team/app", "project_labels": [{"name": "Dev"}]}]
    )
    result = invoke("repos", "q", "--topic", "dev", "--number-topics", "1", "--json", "id")
    assert json.loads(result.stdout) == [{"id": 1}]


@pytest.mark.parametrize("command", ["issues", "prs", "repos"])
def test_web_and_unsupported_combinations_never_request(wire, command, monkeypatch):
    calls, _, invoke = wire
    browser = Mock()
    monkeypatch.setattr(search, "open_in_browser", browser)
    assert invoke(command, "a&b", "-w").exit_code == 0
    assert invoke(command, "q", "--web", "--owner", "me").exit_code == 2
    browser.assert_called_once_with("https://gitcode.com/search?q=a%26b")
    assert not calls
