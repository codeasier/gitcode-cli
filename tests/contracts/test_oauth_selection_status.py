"""Offline CLI consumer; a local selector is not an authenticated account."""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from click.testing import CliRunner

from gitcode_cli import auth_source, cli, config, oauth_account_selection, oauth_credential_store
from gitcode_cli.commands import auth

ROOT = PureWindowsPath("C:/unit/gc")
SECRET = "fixture-secret"
RAW = '{"v":1,"subject":"fixture-subject","login":"fixture-login"}'


def _runner():
    # Before Click 8.2 stderr is merged by default; newer versions remove this option.
    kwargs = {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    return CliRunner(**kwargs)


@pytest.fixture
def isolated(monkeypatch):
    denied = Mock(side_effect=AssertionError("unexpected credential or network use"))
    for owner, attr in (
        (cli, "get_token"),
        (config, "get_token"),
        (auth, "get_token"),
        (auth, "load_config"),
        (auth, "_override"),
        (auth_source.OAuthCredentialStore, "system"),
        (auth_source, "verify_oauth_identity"),
        (auth.AppContext, "client"),
    ):
        monkeypatch.setattr(owner, attr, denied)
    monkeypatch.setenv("GC_TOKEN", SECRET)
    monkeypatch.delenv("GC_GH_PROXY_ACTIVE", raising=False)
    monkeypatch.setattr(config, "CONFIG_DIR", ROOT)
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="win32"))
    backend = Mock(spec=["get", "put", "delete"])
    backend.get.return_value = RAW
    store = oauth_account_selection.OAuthAccountSelectionStore
    factory = Mock(side_effect=lambda root: store(root, backend))
    monkeypatch.setattr(store, "system", factory)
    yield backend, factory
    denied.assert_not_called()
    backend.put.assert_not_called()
    backend.delete.assert_not_called()


def test_cli_selection_reads_only_scoped_metadata(isolated):
    backend, factory = isolated
    result = _runner().invoke(cli.main, ["auth", "status", "--oauth-selection"])
    assert result.exit_code == 0
    assert result.output == "Local GitCode OAuth selection: present (authentication not checked).\n"
    factory.assert_called_once_with(ROOT)
    assert backend.mock_calls == [call.get(oauth_account_selection._target(ROOT))]


@pytest.mark.parametrize(
    "value", [None, SECRET, OSError(SECRET), oauth_credential_store._MissingCredentialError(SECRET)]
)
def test_selection_fails_closed_on_legacy_absence_corruption_or_backend_error(isolated, value):
    backend, _ = isolated
    if isinstance(value, Exception):
        backend.get.side_effect = value
    else:
        backend.get.return_value = value
    res = _runner().invoke(cli.main, ["auth", "status", "--oauth-selection"])
    assert res.exit_code == 1 and not res.stdout
    assert SECRET not in res.stderr and "Traceback" not in res.stderr
    backend.get.assert_called_once()


@pytest.mark.parametrize(
    "args",
    [
        ["--token", SECRET, "auth", "status", "--oauth-selection"],
        ["auth", "status", "--oauth-selection", "--json", "hosts"],
        ["auth", "status", "--oauth-selection", "--active"],
        ["auth", "status", "--oauth-selection", "-q", ".hosts"],
        ["auth", "status", "--oauth-selection", "-t", "T"],
    ],
)
def test_conflicts_fail_before_selector(isolated, args):
    res = _runner().invoke(cli.main, args)
    assert res.exit_code == 2 and not res.stdout and SECRET not in res.stderr
    isolated[1].assert_not_called()


def test_explicit_path_is_direct_cli_only(isolated, monkeypatch):
    monkeypatch.setenv("GC_GH_PROXY_ACTIVE", "1")
    result = _runner().invoke(cli.main, ["auth", "status", "--oauth-selection"])
    assert result.exit_code == 2 and not result.stdout and "Use gc directly" in result.stderr
    isolated[1].assert_not_called()


@pytest.mark.parametrize(
    ("args", "rc", "message"),
    [
        (["auth", "status", "--help"], 0, "--oauth-selection"),
        (["auth", "status", "--oauth-selection"], 1, "Windows only"),
        (["auth", "status", "--unknown-selector"], 2, "No such option"),
    ],
)
def test_process_entry_never_resolves_pat_or_network_before_status_parsing(tmp_path, args, rc, message):
    # Install the guard before importing the actual entry, including native imports.
    # Use no real host environment or OS store; force only this command's platform gate.
    script = """
import sys
from types import SimpleNamespace
def fail(*args, **kwargs):
    raise AssertionError('unexpected PAT resolution')
def audit(event, unused):
    if event.startswith('socket.') or event in {'ctypes.dlopen', 'ctypes.dlsym'}:
        raise AssertionError('unexpected external operation')
sys.addaudithook(audit)
from gitcode_cli import cli, config
from gitcode_cli.commands import auth
assert 'gitcode_cli.oauth_credential_store' not in sys.modules
cli.get_token = config.get_token = auth.get_token = auth.load_config = fail
auth.sys = SimpleNamespace(platform="linux")
cli.main()
"""
    env = {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "GC_TOKEN": SECRET,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
    }
    for name in ("SYSTEMROOT", "WINDIR"):
        if name in os.environ:
            env[name] = os.environ[name]
    res = subprocess.run(
        [sys.executable, "-c", script, *args],
        check=False,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == rc and message in res.stdout + res.stderr
    assert SECRET not in res.stdout + res.stderr and not list(tmp_path.iterdir())
    if rc:
        assert not res.stdout
