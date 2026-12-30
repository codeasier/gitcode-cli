"""No wall-clock delays, network access or real subscriptions."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from inspect import signature
from unittest.mock import Mock, call

import pytest
from click.testing import CliRunner

from gitcode_cli.commands import event
from gitcode_cli.errors import APIError

HEAD = "com.github.pull_request.head.changed.v1"
STATE = "com.github.pull_request.state.changed.v1"
URL = "https://gitcode.com/O/R/pull/7"


@pytest.fixture
def app(monkeypatch, tmp_config_dir):
    clock = Mock()
    clock.monotonic.return_value = 0
    monkeypatch.setattr(event, "time", clock)
    return Mock(repo=None)


def run_event(app, *args):
    runner = CliRunner(**({"mix_stderr": False} if "mix_stderr" in signature(CliRunner).parameters else {}))
    return runner.invoke(event.event_group, list(args), obj={"app": app})


def create(app, *extra):
    return run_event(app, "subscription", "create", "--resource", URL, "--event", HEAD, *extra)


def test_subscription_local_lifecycle(app, tmp_config_dir, monkeypatch):
    monkeypatch.setenv("GC_TOKEN", "never-store-this")
    app.token = "private-value"
    result = create(app, "--event", STATE)
    assert result.exit_code == 0, result.exception
    identity = result.stdout.strip()
    assert identity.startswith("local-")
    repeated = run_event(app, "subscription", "create", "--resource", URL + "/", "--event", f"{STATE},{HEAD}")
    assert repeated.stdout.strip() == identity
    path = tmp_config_dir / "event-subscriptions.json"
    assert list(tmp_config_dir.iterdir()) == [path]
    assert "private-value" not in path.read_text() and "never-store-this" not in path.read_text()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    view = run_event(
        app, "subscription", "view", identity, "--json", "id,eventTypes,resourceUrl,url,eventsUrl,createdAt,expiresAt"
    )
    row = json.loads(view.stdout)
    assert row["id"] == identity and row["resourceUrl"] == URL and row["eventTypes"] == [HEAD, STATE]
    assert row["eventsUrl"] is row["url"] is None
    assert datetime.fromisoformat(row["expiresAt"]) - datetime.fromisoformat(row["createdAt"]) == timedelta(hours=24)
    assert json.loads(run_event(app, "subscription", "ls", "--json", "id").stdout) == [{"id": identity}]
    assert run_event(app, "subscription", "view", identity, "-t", "{{.id}}").stdout == identity
    app.client.assert_not_called()
    app.client.return_value.get.side_effect = [pr(), pr("b")]
    listened = run_event(app, "listen", "--subscription", identity)
    assert json.loads(listened.stdout)["type"] == HEAD
    assert app.client.return_value.mock_calls == [call.get("/repos/O/R/pulls/7")] * 2
    assert run_event(app, "subscription", "delete", identity).exit_code == 0
    assert run_event(app, "listen", "--subscription", identity).exit_code == 1
    assert json.loads(run_event(app, "subscription", "list", "--json", "id").stdout) == []
    app.client.assert_called_once()


def test_local_expiry_and_limit(app, tmp_config_dir):
    first = create(app).stdout.strip()
    second = create(app, "--event", STATE).stdout.strip()
    assert json.loads(run_event(app, "subscription", "list", "-L", "1", "--json", "id").stdout) == [{"id": second}]
    path = tmp_config_dir / "event-subscriptions.json"
    rows = json.loads(path.read_text())
    created = datetime.now(timezone.utc) - timedelta(days=2)
    rows[1].update(createdAt=created.isoformat(), expiresAt=(created + timedelta(days=1)).isoformat())
    path.write_text(json.dumps(rows))
    assert run_event(app, "listen", "--subscription", first).exit_code == 1
    assert create(app).stdout.strip() != first
    assert len(json.loads(path.read_text())) == 2
    app.client.assert_not_called()


@pytest.mark.parametrize("extra", [("--json", "secret"), ("--event", "bad"), ("--jq", ".", "--template", "x")])
def test_no_file_on_invalid_subscription(app, tmp_config_dir, extra):
    assert create(app, *extra).exit_code == 2
    assert not list(tmp_config_dir.iterdir())
    app.client.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        URL + "?access_token=secret",
        URL.replace("https://", "https://user:pass@"),
        URL + "#secret",
        URL.replace("gitcode", "github"),
    ],
)
def test_no_secret_resource_saved(app, tmp_config_dir, url):
    result = run_event(app, "subscription", "create", "--resource", url, "--event", HEAD)
    assert result.exit_code != 0 and "secret" not in result.stdout + result.stderr
    assert not list(tmp_config_dir.iterdir())


def test_corrupted_storage_not_used_or_replaced(app, tmp_config_dir):
    identity = create(app).stdout.strip()
    path = tmp_config_dir / "event-subscriptions.json"
    rows = json.loads(path.read_text())
    rows[0]["resourceUrl"] += "?token=never-echo-this"
    path.write_text(json.dumps(rows))
    for args in (
        ["listen", "--subscription", identity],
        ["subscription", "list"],
        ["subscription", "delete", identity],
    ):
        result = run_event(app, *args)
        assert result.exit_code == 1 and "never-echo-this" not in result.stdout + result.stderr
    assert create(app).exit_code == 1
    assert json.loads(path.read_text()) == rows
    app.client.assert_not_called()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlinks and modes")
def test_linked_or_public_storage_rejected(app, tmp_config_dir):
    path = tmp_config_dir / "event-subscriptions.json"
    other = tmp_config_dir / "other"
    other.write_text("[]")
    path.symlink_to(other)
    assert create(app).exit_code == 1 and other.read_text() == "[]"
    path.unlink()
    path.write_text("[]")
    path.chmod(0o644)
    assert create(app).exit_code == 1 and path.read_text() == "[]"


def test_atomic_save_failure_preserves_previous_file(app, tmp_config_dir, monkeypatch):
    identity = create(app).stdout.strip()
    monkeypatch.setattr(event.local.os, "replace", Mock(side_effect=OSError))
    assert create(app, "--event", STATE).exit_code == 1
    assert json.loads(run_event(app, "subscription", "list", "--json", "id").stdout) == [{"id": identity}]
    assert len(list(tmp_config_dir.iterdir())) == 1


def invoke(app, *args, resource=URL):
    runner = CliRunner(**({"mix_stderr": False} if "mix_stderr" in signature(CliRunner).parameters else {}))
    return runner.invoke(event.event_group, ["listen", "--resource", resource, *args], obj={"app": app})


def pr(sha="a", state="open", draft=False):
    return {"number": 7, "head": {"sha": sha}, "state": state, "draft": draft}


def test_listen_ignores_baseline_and_unchanged_snapshot(app):
    client = app.client.return_value
    client.get.side_effect = [pr(), pr(), pr("b", draft=True)]
    result = invoke(app, "--event", f"{STATE},{HEAD}", "--event", HEAD, "--count", "2")
    assert result.exit_code == 0, result.exception
    assert "Polling" in result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert [row["type"] for row in rows] == [STATE, HEAD]
    assert all(
        row["data"] == {"api_url": "https://api.gitcode.com/api/v5/repos/O/R/pulls/7", "synthetic": True}
        for row in rows
    )
    assert rows[0]["id"] != rows[1]["id"]
    assert client.mock_calls == [call.get("/repos/O/R/pulls/7")] * 3


def test_default_count_ignores_unrequested_changes(app):
    app.client.return_value.get.side_effect = [pr(), pr("b"), pr("b", "merged")]
    result = invoke(app, "--event", STATE, "-t", "{{.type}}")
    assert result.exit_code == 0 and result.stdout == STATE


def test_timeout_does_not_fetch_again(app):
    app.client.return_value.get.return_value = pr()
    event.time.monotonic.side_effect = [0, 0, 2]
    result = invoke(app, "--event", HEAD, "--follow", "--timeout", "2s")
    assert result.exit_code == 8 and not result.stdout
    event.time.sleep.assert_called_once_with(2)
    app.client.return_value.get.assert_called_once()


@pytest.mark.parametrize(
    "args",
    [
        ("--count", "2", "--follow"),
        ("--timeout", "0"),
        ("--timeout", "bad"),
        ("--event", "other"),
        ("--subscription", "id"),
        ("-q", ".", "-t", "x"),
    ],
)
def test_invalid_options_before_client(app, args):
    assert invoke(app, "--event", HEAD, *args).exit_code == 2
    app.client.assert_not_called()


@pytest.mark.parametrize(
    "url", [URL.replace("gitcode", "github"), URL + "?token=x", URL.replace("/O/", "/../"), URL + "#comment"]
)
def test_bad_target_before_client(app, url):
    assert invoke(app, "--event", STATE, resource=url).exit_code != 0
    app.client.assert_not_called()


@pytest.mark.parametrize("bad", [None, {**pr(), "number": 8}, pr(""), pr(state="unknown"), pr(draft=0)])
def test_invalid_snapshot_never_emitted(app, bad):
    app.client.return_value.get.side_effect = [pr(), bad]
    result = invoke(app, "--event", HEAD, "--event", STATE)
    assert isinstance(result.exception, APIError) and not result.stdout
