"""Exercise the org/discussion Click groups with only a synthetic, in-process client."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, call

import click
import pytest
from click.testing import CliRunner

from gitcode_cli.commands import _community_pages
from gitcode_cli.commands.discussion import discussion_group
from gitcode_cli.commands.org import org_group
from gitcode_cli.errors import APIError, GCError
from gitcode_cli.gh_proxy import ProxyError, validate_gitcode_command


@pytest.fixture
def client():
    return MagicMock()


@pytest.fixture
def run(client, tmp_config_dir):
    @click.group()
    @click.option("-R", "repo")
    @click.pass_context
    def root(ctx, repo):
        app = MagicMock()
        app.client.return_value = client
        app.repo = repo
        ctx.obj = {"app": app}

    root.add_command(org_group)
    root.add_command(discussion_group)
    runner = CliRunner()

    def invoke(*args, stdin=None):
        return runner.invoke(root, list(args), input=stdin)

    return invoke


def row(number, *, closed=0, updated="2026-01-01T00:00:00Z", **kwargs):
    return {
        "id": str(number),
        "number": number,
        "title": f"Topic {number}",
        "is_closed": closed,
        "updated_at": updated,
        **kwargs,
    }


def test_org_list_paginated_and_limited(run, client):
    client.get.side_effect = [[{"login": f"org{i}"} for i in range(100)], [{"login": "last"}, {"login": "omit"}]]
    result = run("org", "ls", "-L", "101")
    assert result.exit_code == 0
    assert len(result.output.splitlines()) == 101
    assert result.output.splitlines()[-1] == "last"
    assert client.get.call_args_list == [call("/users/orgs", params={"page": p, "per_page": 100}) for p in (1, 2)]


def test_org_empty(run, client):
    client.get.return_value = []
    result = run("org", "list")
    assert result.exit_code == 0 and result.output == ""
    client.get.assert_called_once_with("/users/orgs", params={"page": 1, "per_page": 30})


@pytest.mark.parametrize("rows", [{}, [None], [{"id": "1"}], [{"login": "a"}, {"login": "a"}]])
def test_org_rejects_malformed_pages_without_partial_output(run, client, rows):
    client.get.return_value = rows
    result = run("org", "list")
    assert isinstance(result.exception, APIError)
    assert not result.output


def test_default_state_updated_order_uses_all_pages(run, client):
    page1 = [row(i) for i in range(1, 101)]
    page2 = [
        row(101, closed=1, updated="2026-02-01T00:00:00Z"),
        row(102, updated="2026-01-01T03:30:00+02:00"),
        row(103, updated="2026-01-01T02:00:00Z"),
    ]
    client.get.side_effect = [page1, page2]
    result = run("-R", "O/R", "discussion", "ls", "-L", "2", "--json", "number,title")
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == [{"number": 103, "title": "Topic 103"}, {"number": 102, "title": "Topic 102"}]
    assert client.get.call_args_list == [
        call("/repos/O/R/discuss", params={"page": p, "per_page": 100, "sort": "created", "direction": "desc"})
        for p in (1, 2)
    ]


def test_created_order_filters_across_pages(run, client):
    client.get.side_effect = [
        [row(i) for i in range(100, 0, -1)],
        [
            row(103, closed=1),
            row(102, closed=1, author={"login": "a"}, category={"name": "Other"}),
            row(101, closed=1, author={"login": "a"}, category={"name": "News"}),
        ],
    ]
    result = run(
        "discussion",
        "list",
        "-R",
        "O/R",
        "--sort",
        "created",
        "--state",
        "closed",
        "-c",
        "News",
        "-A",
        "a",
        "-S",
        "hello",
        "-L",
        "1",
    )
    assert result.exit_code == 0, result.exception
    assert "#101\tCLOSED\tTopic 101" in result.output
    assert len(client.get.call_args_list) == 2
    assert client.get.call_args.kwargs["params"] == {
        "page": 2,
        "per_page": 100,
        "sort": "created",
        "direction": "desc",
        "search": "hello",
    }


@pytest.mark.parametrize(
    "response",
    [
        [row(1, updated="not a time")],
        [row(1, updated="2026-01-01")],
        [row(1, closed="alien")],
    ],
)
def test_unknown_state_or_update_not_silently_guessed(run, client, response):
    client.get.return_value = response
    result = run("discussion", "list", "-R", "O/R")
    assert isinstance(result.exception, APIError)
    assert not result.output


def test_page_safety_cap_fails_explicitly(run, client, monkeypatch):
    monkeypatch.setattr(_community_pages, "_MAX_PAGES", 1)
    client.get.return_value = [row(i) for i in range(1, 101)]
    result = run("discussion", "list", "-R", "O/R", "-L", "1")
    assert isinstance(result.exception, APIError)
    assert "incomplete" in str(result.exception)
    assert not result.output


@pytest.mark.parametrize(
    "args",
    [
        ["view", "4", "-R", "github.com/O/R"],
        ["create", "-R", "github.com/O/R", "-t", "x", "-c", "y", "-b", "z"],
        ["comment", "0", "-b", "comment"],
        ["edit", "7", "-R", "O/R"],
        ["list", "-L", "0"],
        ["list", "-R", "O/R", "--json", "body"],
        ["view", "2", "--json", "reactionGroups"],
        ["comment", "5", "-b", "body", "-F", "-"],
        ["create", "-R", "O/R", "-t", " ", "-c", "cat", "-b", "x"],
    ],
)
def test_bad_input_no_api_call(run, client, args):
    assert run("discussion", *args).exit_code != 0
    assert not client.mock_calls


def test_view_with_comments_reads_exact_endpoints(run, client):
    client.get.side_effect = [
        row(2, md_content="body", is_lock=1, is_answered="0"),
        [{"id": "a", "md_content": "first"}],
    ]
    result = run(
        "discussion",
        "view",
        "2",
        "-R",
        "O/R",
        "-c",
        "--order",
        "oldest",
        "--json",
        "number,body,comments,locked,answered",
    )
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == {
        "number": 2,
        "body": "body",
        "comments": [{"id": "a", "md_content": "first"}],
        "locked": True,
        "answered": False,
    }
    assert client.get.call_args_list == [
        call("/repos/O/R/discuss/2"),
        call("/repos/O/R/discuss/2/comment", params={"order": "time_asc", "page": 1, "per_page": 30}),
    ]


def test_view_human(run, client):
    client.get.side_effect = [
        row(2, md_content="hello"),
        [{"id": "x", "md_content": "question", "author": {"login": "a"}}],
    ]
    result = run("-R", "O/R", "discussion", "view", "2", "-c")
    assert result.exit_code == 0 and "hello" in result.output and "a: question" in result.output


def test_view_rejects_wrong_number(run, client):
    client.get.return_value = row(3)
    assert isinstance(run("-R", "O/R", "discussion", "view", "2").exception, APIError)
    client.get.assert_called_once()


def reply(identity="child", **overrides):
    return {
        "id": identity,
        "created_at": "2026-01-01T01:00:00Z",
        "author": {"login": "writer", "avatar_url": "not exposed"},
        "md_content": "reply body",
        "content": "rendered body is not exposed",
        "is_hide": 0,
        "is_deleted": 0,
        **overrides,
    }


def parent_row(identity="p", **fields):
    return {"id": identity, "is_hide": 0, "is_deleted": 0, **fields}


def test_replies_reads_one_exact_page_in_server_order(run, client):
    client.get.side_effect = [[parent_row("parent")], [reply("z", parent_id="parent", type=2), reply("a")]]
    result = run(
        "-R",
        "gitcode.com/Owner/Repo",
        "discussion",
        "replies",
        "8",
        "parent",
        "--page",
        "3",
        "--per-page",
        "2",
        "--json",
        "id,author,body,createdAt",
    )
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == [
        {"id": identity, "author": "writer", "body": "reply body", "createdAt": "2026-01-01T01:00:00Z"}
        for identity in ("z", "a")
    ]
    assert client.mock_calls == [
        call.get("/repos/Owner/Repo/discuss/8/comment", params={"page": 1, "per_page": 100, "order": "time_asc"}),
        call.get("/repos/Owner/Repo/discuss/8/comment/parent/reply", params={"page": 3, "per_page": 2}),
    ]


def test_verified_parent_can_have_an_empty_reply_page(run, client):
    client.get.side_effect = [[parent_row("parent")], []]
    result = run("discussion", "replies", "8", "parent", "-R", "O/R", "--json", "id")
    assert result.exit_code == 0 and json.loads(result.output) == []
    assert client.get.call_args_list == [
        call("/repos/O/R/discuss/8/comment", params={"page": 1, "per_page": 100, "order": "time_asc"}),
        call("/repos/O/R/discuss/8/comment/parent/reply", params={"page": 1, "per_page": 20}),
    ]


@pytest.mark.parametrize("flag", ["is_hide", "is_deleted"])
def test_reply_visibility_hides_author_and_body_in_json(run, client, flag):
    client.get.side_effect = [[parent_row()], [reply(**{flag: 1})]]
    result = run("-R", "O/R", "discussion", "replies", "7", "p", "--json", "id,body,author,hidden,deleted")
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output) == [
        {"id": "child", "body": None, "author": None, "hidden": flag == "is_hide", "deleted": flag == "is_deleted"}
    ]


def test_reply_json_roundtrips_unicode_and_controls_without_emitting_terminal_bytes(run, client):
    body = "说\U0001f48e\nmarkdown\t\u0000\u001b\u007f\u009b\u202e"
    client.get.side_effect = [[parent_row()], [reply(md_content=body)]]
    result = run("-R", "O/R", "discussion", "replies", "7", "p", "--json", "body,id")
    assert result.exit_code == 0, result.exception
    data = result.stdout_bytes
    assert all(ch == 10 or 32 <= ch < 127 for ch in data)
    assert json.loads(data) == [{"body": body, "id": "child"}]
    assert client.get.call_count == 2


@pytest.mark.parametrize("args", [(), ("--json", "body"), ("--json", "id")])
def test_invalid_unicode_reply_fails_before_any_table_or_json_output(run, client, args):
    client.get.side_effect = [[parent_row()], [reply("ok"), reply(md_content="bad\ud800text")]]
    result = run("-R", "O/R", "discussion", "replies", "7", "p", *args)
    assert isinstance(result.exception, APIError)
    assert "Invalid Unicode" in str(result.exception)
    assert not result.stdout_bytes
    assert client.get.call_count == 2


def test_reply_table_omits_hidden_content_and_escapes_controls(run, client):
    client.get.side_effect = [[parent_row()], [reply("x", md_content="line 1\nline 2\x1b[2J"), reply("y", is_hide=1)]]
    result = run("-R", "O/R", "discussion", "replies", "7", "p")
    assert result.exit_code == 0, result.exception
    assert result.output == "x writer (2026-01-01T01:00:00Z)\n  line 1\n  line 2\\x1b[2J\ny [hidden]\n"


@pytest.mark.parametrize(
    "args",
    [
        ["0", "p"],
        ["1"],
        ["1", ""],
        ["1", ".."],
        ["1", "a/b"],
        ["1", "a%2Fb"],
        ["1", "a\\b"],
        ["1", "a b"],
        ["1", "a\x1b"],
        ["1", "https://gitcode.com/O/R/discussions/1"],
        ["1", "p?other"],
        ["1", "p", "-R", "github.com/O/R"],
        ["1", "p", "-R", ""],
        ["1", "p", "-R", "O/%2e%2e"],
        ["1", "p", "--page", "0"],
        ["1", "p", "--per-page", "101"],
        ["1", "p", "--json", "content"],
    ],
)
def test_reply_invalid_selection_does_not_access_api(run, client, args):
    assert run("-R", "O/R", "discussion", "replies", *args).exit_code != 0
    assert not client.mock_calls


@pytest.mark.parametrize(
    "bad_row",
    [
        None,
        reply("p"),
        reply("ok"),
        reply(""),
        reply(123),
        reply(parent_id="wrong"),
        reply(type=1),
        reply(type=True),
        reply(type="2"),
        reply(type=2.0),
        reply(type=None),
        reply(is_hide=True),
        reply(is_deleted=2),
        reply(is_hide=None),
        reply(author={}),
        reply(md_content=None),
        reply(created_at=""),
        reply(created_at="time\nnewline"),
    ],
)
def test_malformed_reply_after_a_good_row_fails_without_partial_output(run, client, bad_row):
    client.get.side_effect = [[parent_row()], [reply("ok"), bad_row]]
    result = run("-R", "O/R", "discussion", "replies", "7", "p")
    assert isinstance(result.exception, APIError)
    assert not result.output
    assert client.get.call_count == 2


@pytest.mark.parametrize("rows", [{"replies": []}, [reply("a"), reply("b")]])
def test_replies_bad_page_shape_or_exceeds_limit(run, client, rows):
    client.get.side_effect = [[parent_row()], rows]
    result = run("-R", "O/R", "discussion", "replies", "7", "p", "--per-page", "1")
    assert isinstance(result.exception, APIError)
    assert not result.output
    assert client.get.call_count == 2


def test_replies_direct_command_only():
    with pytest.raises(ProxyError, match="refusing to fall back"):
        validate_gitcode_command(["discussion", "replies", "7", "p"])


def test_single_post_create_with_stdin(run, client):
    client.post.return_value = row(2, title="Title", md_content="one\ntwo\n", category={"name": "Q&A"})
    result = run("discussion", "create", "-R", "O/R", "-t", "Title", "-c", "Q&A", "-F", "-", stdin="one\ntwo\n")
    assert result.exit_code == 0 and "#2" in result.output
    assert client.mock_calls == [
        call.post("/repos/O/R/discuss", json={"title": "Title", "category_name": "Q&A", "md_content": "one\ntwo\n"})
    ]


def test_single_put_edit(run, client):
    client.put.return_value = row(7, title="Title", md_content="text", category={"name": "Q&A"})
    result = run("discussion", "edit", "7", "-R", "O/R", "-t", "Title", "-c", "Q&A", "-b", "text")
    assert result.exit_code == 0 and "#7" in result.output
    assert client.mock_calls == [
        call.put("/repos/O/R/discuss/7", json={"title": "Title", "category_name": "Q&A", "md_content": "text"})
    ]


@pytest.mark.parametrize(("flag", "value"), [("--answered", 1), ("--answered=true", 1), ("--answered=false", 0)])
def test_discussion_answer_and_label_filters_before_limit(run, client, flag, value):
    labels = [{"name": name} for name in ("help wanted", "bug", "docs")]
    client.get.return_value = [
        row(1, labels=labels, is_answered=1 - value),
        row(2, labels=labels[:2], is_answered=value),
        row(3, labels=labels, is_answered=value),
    ]
    result = run(
        "discussion",
        "ls",
        "-R",
        "O/R",
        flag,
        "-l",
        "bug,help wanted",
        "--label",
        "docs",
        "-L",
        "1",
        "--json",
        "number",
        "-t",
        "{{range .}}{{.number}}{{end}}",
    )
    assert result.exit_code == 0 and result.output == "3"


@pytest.mark.parametrize("flag", ["--answered=false", "--label=docs"])
def test_missing_filter_data_is_not_a_negative_answer(run, client, flag):
    client.get.return_value = [row(1)]
    result = run("discussion", "list", "-R", "O/R", flag)
    assert isinstance(result.exception, APIError)


def test_discussion_url_and_comments_projection(run, client):
    client.get.side_effect = [row(7), [{"id": "c"}]]
    result = run("discussion", "view", "https://gitcode.com/O/R/discussions/7", "--json", "state,comments")
    assert result.exit_code == 0
    assert json.loads(result.output) == {"state": "OPEN", "comments": [{"id": "c"}]}
    assert client.get.call_args_list[0] == call("/repos/O/R/discuss/7")


@pytest.mark.parametrize(("flag", "field"), [("-b", "md_content"), ("-t", "title"), ("-c", "category_name")])
def test_partial_edit_no_read_or_unrequested_fields(run, client, flag, field):
    client.put.return_value = row(7, title="new", md_content="new", category={"name": "new"})
    result = run("discussion", "edit", "https://gitcode.com/O/R/discussions/7", flag, "new")
    assert result.exit_code == 0
    assert client.mock_calls == [call.put("/repos/O/R/discuss/7", json={field: "new"})]


@pytest.mark.parametrize(
    "target",
    [
        "https://github.com/O/R/discussions/7",
        "https://gitcode.com/O/X/discussions/7",
        "https://gitcode.com/O/R/discussions/7#discussioncomment-../2",
        "https://gitcode.com/O/../discussions/7",
    ],
)
def test_comment_rejects_ambiguous_target(run, client, target):
    result = run("discussion", "comment", target, "-R", "O/R", "-b", "new")
    assert result.exit_code != 0 and not client.mock_calls


def test_after_filters_sorts_then_limits(run, client):
    client.get.return_value = [row(3), row(2, closed=1), row(1, updated="2026-02-01T00:00:00Z")]
    result = run("-R", "O/R", "discussion", "list", "--after", "1", "-L", "1", "--json", "number,url")
    assert json.loads(result.output) == [{"number": 3, "url": "https://gitcode.com/O/R/discussions/3"}]
    result = run("-R", "O/R", "discussion", "list", "--after", "2")
    assert result.exit_code == 2 and "not found" in result.output


def test_after_comment_id(run, client):
    client.get.side_effect = [row(1), [{"id": "a"}, {"id": "b"}, {"id": "c"}]]
    result = run("-R", "O/R", "discussion", "view", "1", "--after", "a", "-L", "1", "--json", "comments")
    assert json.loads(result.output) == {"comments": [{"id": "b"}]}


@pytest.mark.parametrize("command,suffix", [(["list"], ""), (["view", "9"], "/9")])
def test_web_no_transport(run, client, monkeypatch, command, suffix):
    browser = MagicMock()
    monkeypatch.setattr("gitcode_cli.commands.discussion.open_in_browser", browser)
    assert run("-R", "O/R", "discussion", *command, "-w").exit_code == 0
    browser.assert_called_once_with("https://gitcode.com/O/R/discussions" + suffix)
    assert not client.mock_calls


@pytest.mark.parametrize(
    "command", [["create", "-l", "bug"], ["edit", "7", "--add-label", "bug"], ["edit", "7", "--remove-label", "bug"]]
)
def test_no_partial_label_write(run, client, command):
    result = run("-R", "O/R", "discussion", *command, "-t", "T", "-c", "C", "-b", "B")
    assert result.exit_code == 2 and "website" in result.output
    assert not client.mock_calls


def test_reply_and_edit_verified_target(run, client):
    parent = {"id": "p", "is_hide": 0, "is_deleted": 0}
    client.get.side_effect = [row(7), [parent], row(7), [parent]]
    client.post.return_value = {"id": "r", "type": 2, "parent_id": "p", "discuss_id": "7", "md_content": "reply"}
    result = run("discussion", "comment", "https://gitcode.com/O/R/discussions/7#discussioncomment-p", "-b", "reply")
    assert result.exit_code == 0, result.exception
    client.post.assert_called_once_with("/repos/O/R/discuss/7/comment/p/reply", json={"md_content": "reply"})
    client.put.return_value = {"id": "p", "type": 1, "discuss_id": "7", "md_content": "edited"}
    result = run("-R", "O/R", "discussion", "comment", "7", "--comment-id", "p", "--edit", "-b", "edited")
    assert result.exit_code == 0, result.exception
    client.put.assert_called_once_with("/repos/O/R/discuss/7/comment/p", json={"md_content": "edited"})


def test_delete_only_after_confirmation_and_membership(run, client):
    args = ["-R", "O/R", "discussion", "comment", "7", "--comment-id", "p", "--delete"]
    assert run(*args, stdin="n\n").exit_code != 0 and not client.mock_calls
    client.get.side_effect = [[], [{"id": "p", "is_hide": 0, "is_deleted": 0}]]
    assert run(*args, "--yes").exit_code != 0
    client.request.assert_not_called()
    client.request.return_value = ""
    assert run(*args, "--yes").exit_code == 0
    client.request.assert_called_once_with("DELETE", "/repos/O/R/discuss/7/comment/p", response_format="text")


@pytest.mark.parametrize(
    "args",
    [
        ["--yes"],
        ["--delete"],
        ["--edit", "-b", "text"],
        ["--comment-id", "p", "--delete", "--edit"],
        ["--comment-id", "p", "--delete", "-b", "x"],
    ],
)
def test_invalid_comment_options_no_network(run, client, args):
    assert run("-R", "O/R", "discussion", "comment", "7", *args).exit_code == 2
    assert not client.mock_calls


def test_single_post_comment(run, client):
    client.get.return_value = row(7, id="discussion-immutable-id")
    client.post.return_value = {"id": "c1", "discuss_id": "discussion-immutable-id", "md_content": "text", "type": 1}
    result = run("discussion", "comment", "7", "-R", "O/R", "-b", "text")
    assert result.exit_code == 0 and "c1" in result.output
    assert client.mock_calls == [
        call.get("/repos/O/R/discuss/7"),
        call.post("/repos/O/R/discuss/7/comment", json={"md_content": "text"}),
    ]


@pytest.mark.parametrize(
    ("args", "result"),
    [
        (["create", "-t", "t", "-c", "c", "-b", "b"], {}),
        (["edit", "7", "-t", "t", "-c", "c", "-b", "b"], {"number": 6}),
        (["comment", "2", "-b", "hello"], None),
    ],
)
def test_uncertain_write_never_retried(run, client, args, result):
    client.post.return_value = client.put.return_value = result
    client.get.return_value = row(2)
    response = run("-R", "O/R", "discussion", *args)
    assert isinstance(response.exception, GCError) and "before retrying" in str(response.exception)
    mutation = client.put if args[0] == "edit" else client.post
    mutation.assert_called_once()
    assert client.get.call_count == int(args[0] == "comment")
    assert not response.output


@pytest.mark.parametrize("command", ["create", "edit"])
@pytest.mark.parametrize(
    "different",
    [
        {"id": ""},
        {"id": "x\x1b"},
        {"number": True},
        {"title": "old"},
        {"md_content": "old"},
        {"category": {"name": "Old"}},
        {"category": "Q&A"},
    ],
)
def test_discussion_write_response_must_match_request(run, client, command, different):
    client.post.return_value = client.put.return_value = {
        **row(7, title="Title", md_content="body", category={"name": "Q&A"}),
        **different,
    }
    number = ("7",) if command == "edit" else ()
    response = run("-R", "O/R", "discussion", command, *number, "-t", "Title", "-b", "body", "-c", "Q&A")
    assert isinstance(response.exception, APIError) and "before retrying" in str(response.exception)
    assert not response.output
    (client.put if command == "edit" else client.post).assert_called_once()
    client.get.assert_not_called()


@pytest.mark.parametrize("readback", [None, row(8), row(7, id="  "), row(7, id=123), {"number": "7", "id": "opaque"}])
def test_comment_requires_proven_parent_before_post(run, client, readback):
    client.get.return_value = readback
    response = run("-R", "O/R", "discussion", "comment", "7", "-b", "body")
    assert isinstance(response.exception, APIError) and "no comment was submitted" in str(response.exception)
    assert not response.output
    client.get.assert_called_once_with("/repos/O/R/discuss/7")
    client.post.assert_not_called()


@pytest.mark.parametrize(
    "different",
    [
        {"discuss_id": "7"},
        {"discuss_id": "other"},
        {"id": ""},
        {"id": " c1 "},
        {"md_content": "old"},
        {"type": 2},
        {"type": True},
        {"type": "1"},
    ],
)
def test_comment_response_must_confirm_parent_type_and_body(run, client, different):
    client.get.return_value = row(7, id="parent-opaque")
    client.post.return_value = {"id": "c1", "discuss_id": "parent-opaque", "md_content": "body", "type": 1, **different}
    response = run("-R", "O/R", "discussion", "comment", "7", "-b", "body")
    assert isinstance(response.exception, APIError) and "before retrying" in str(response.exception)
    assert not response.output
    assert client.mock_calls == [
        call.get("/repos/O/R/discuss/7"),
        call.post("/repos/O/R/discuss/7/comment", json={"md_content": "body"}),
    ]


@pytest.mark.parametrize("json_output", [(), ("--json", "number,comments")])
@pytest.mark.parametrize(
    "malformed",
    [{"id": "wrong", "author": "not-object"}, {"id": "bad-body", "md_content": []}, {"id": 123}, {"id": "bad\x1b"}],
)
def test_view_never_prints_partial_output_when_comments_malformed(run, client, json_output, malformed):
    client.get.side_effect = [row(7, md_content="topic"), [{"id": "valid", "md_content": "first"}, malformed]]
    response = run("-R", "O/R", "discussion", "view", "7", "--comments", *json_output)
    assert isinstance(response.exception, APIError) and "Invalid discussion comment" in str(response.exception)
    assert not response.output
