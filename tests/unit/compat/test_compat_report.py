from __future__ import annotations

import json

from click.testing import CliRunner

from gitcode_cli.cli import main
from gitcode_cli.compat import (
    CompatStatus,
    iter_entries,
    render_markdown_report,
    statistics,
)


def test_statistics_groups_by_top_level_command() -> None:
    stats = statistics()
    assert set(stats) == {entry.command.split()[0] for entry in iter_entries()}
    assert set(stats.keys()) >= {
        "auth",
        "issue",
        "pr",
        "repo",
        "api",
        "release",
        "search",
        "label",
        "org",
        "discussion",
        "run",
        "workflow",
    }
    for bucket in stats.values():
        # Only status_kind keys, e.g. "implemented_subcommand" or
        # "not_in_cli_flag" — both status and kind are separated by an underscore.
        valid_statuses = {s.value for s in CompatStatus}
        valid_kinds = {"subcommand", "flag"}
        for key, count in bucket.items():
            assert count > 0
            # Try the longest-status match first so "not_in_cli" wins over "not".
            status: str | None = None
            kind: str | None = None
            for candidate in sorted(valid_statuses, key=len, reverse=True):
                if key.startswith(candidate + "_"):
                    status = candidate
                    kind = key[len(candidate) + 1 :]
                    break
            assert status is not None and kind in valid_kinds, f"unparseable key {key!r}"


def test_statistics_total_matches_iter_entries() -> None:
    stats = statistics()
    total = sum(sum(bucket.values()) for bucket in stats.values())
    assert total == sum(1 for _ in iter_entries())
    totals = render_markdown_report().strip().splitlines()[-1].replace("**", "").split("|")
    assert [int(value) for value in totals[2:-1]] == [
        *(len(list(iter_entries(statuses=[status]))) for status in CompatStatus),
        total,
    ]


def test_render_markdown_report_includes_legend_and_sections() -> None:
    md = render_markdown_report()
    assert "Status legend" in md
    assert "## auth" in md
    assert "## issue" in md
    assert "## pr" in md
    assert "## repo" in md
    assert "## release" in md
    assert "| `release upload` | implemented |" in md
    assert "callback registration. (direct gc only)" in md
    for group in ("search", "label", "org", "discussion"):
        assert f"## {group}" in md
    assert "## run" in md and "## workflow" in md
    assert "| `pr checks` | implemented | Separate v5 gates and exact-head v8 runs. (direct gc only) |" in md
    assert "Statistics" in md
    # Implementation status should dominate.
    assert "implemented" in md


def test_render_markdown_report_uses_real_flags() -> None:
    md = render_markdown_report()
    assert "| `auth status` | `--json` | implemented |" in md
    assert "| `pr diff` | `--patch` | implemented |" in md
    assert "| `pr edit` | `-B/--base` | unsupported |" in md
    # And the unsupported marker key from the capabilities module.
    assert "PR_EDIT_BASE" in md or "base branch" in md


def test_iter_entries_filters_by_group() -> None:
    auth_entries = list(iter_entries(groups=["auth"]))
    issue_entries = list(iter_entries(groups=["issue"]))
    assert all(e.command.startswith("auth ") for e in auth_entries)
    assert all(e.command.split()[0] == "issue" for e in issue_entries)
    assert auth_entries and issue_entries


def test_iter_entries_filters_by_status() -> None:
    unsupported = list(iter_entries(statuses=[CompatStatus.UNSUPPORTED]))
    assert unsupported
    assert all(e.status is CompatStatus.UNSUPPORTED for e in unsupported)


def test_gc_compat_report_runs() -> None:
    result = CliRunner().invoke(main, ["compat", "report", "--stdout"])
    assert result.exit_code == 0, result.output
    assert "gc ↔ gh compatibility matrix" in result.output


def test_gc_compat_stats_runs_as_json() -> None:
    result = CliRunner().invoke(main, ["compat", "stats"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload == statistics()


def test_gc_compat_list_filters_pending() -> None:
    result = CliRunner().invoke(main, ["compat", "list", "--status", "pending"])
    assert result.exit_code == 0, result.output
    expected = list(iter_entries(statuses=[CompatStatus.PENDING]))
    assert len(result.output.splitlines()) == len(expected)
    assert all("pending" in line and "unsupported" not in line for line in result.output.splitlines())
