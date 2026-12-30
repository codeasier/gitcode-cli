from __future__ import annotations

import base64
import hashlib
import json
import runpy
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from click.testing import CliRunner

from gitcode_cli import config
from gitcode_cli import oauth_accounts as accounts
from gitcode_cli import oauth_pkce as pkce
from gitcode_cli.cli import main
from gitcode_cli.errors import AuthError
from gitcode_cli.gh_proxy import dispatch
from gitcode_cli.oauth_identity import OAuthIdentity

APP = pkce.Registration("test-app", 0, frozenset({"profile"}))
WHO = OAuthIdentity("subject-1", "alice")
GRANT = pkce.Grant(WHO, "synthetic-access", "synthetic-refresh", 1, APP.scopes)


def test_registered_proxy_forwards_web(monkeypatch):
    monkeypatch.setattr("gitcode_cli.oauth_registration.REGISTRATION", APP)
    monkeypatch.delitem(sys.modules, "gitcode_cli.compat.entries", raising=False)
    entries = runpy.run_module("gitcode_cli.compat.entries")["ENTRIES"]
    monkeypatch.setattr("gitcode_cli.gh_proxy.iter_entries", lambda: iter(entries))
    calls = []
    monkeypatch.setattr("gitcode_cli.gh_proxy._exec", lambda *args: calls.append(args) or 0)
    assert dispatch(["auth", "login", "-w"], {"GC_GH_TARGET": "gitcode"}) == 0
    assert calls[0][1] == ["-m", "gitcode_cli.cli", "auth", "login", "-w"]


@pytest.mark.parametrize(
    "query",
    [
        "code=x",
        "state=ok",
        "state=wrong&code=x",
        "state=ok&code=x&code=y",
        "state=ok&state=ok&code=x",
        "state=ok&code=x&error=denied",
        "state=ok&code=%00",
        "state=ok&code=%GG",
        "state=ok&code=",
        "state=ok&code=x#fragment",
    ],
)
def test_reject_callback(query):
    assert pkce._callback(f"GET /callback?{query} HTTP/1.1\r\nHost: localhost".encode(), "localhost", "ok") is None


def test_browser_roundtrip_and_replay(monkeypatch, capsys):
    seen = []

    def browser(url):
        parsed = urlsplit(url)
        assert parsed.netloc == "gitcode.com" and parsed.path == "/oauth/authorize"
        fields = parse_qs(parsed.query)
        assert fields["code_challenge_method"] == ["S256"]
        assert fields["prompt"] == ["consent"]
        redirect = urlsplit(fields["redirect_uri"][0])
        assert redirect.hostname == "127.0.0.1"
        seen.append(fields)
        for path, host, state in [
            ("/bad", redirect.netloc, fields["state"]),
            ("/callback", "localhost", fields["state"]),
            ("/callback", redirect.netloc, seen[0]["state"]),
            ("/callback", redirect.netloc, fields["state"]),
        ]:
            with socket.create_connection((redirect.hostname, redirect.port), timeout=1) as sock:
                sock.sendall(f"GET {path}?state={state[0]}&code=one HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())

    def exchange(form, scopes, expected):
        assert expected == WHO and scopes == APP.scopes
        verifier = form.pop("code_verifier")
        assert form == {"client_id": APP.client_id, "grant_type": "authorization_code", "code": "one"}
        digest = hashlib.sha256(verifier.encode()).digest()
        assert seen[-1]["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
        return GRANT

    monkeypatch.setattr(pkce, "_open_browser", browser)
    monkeypatch.setattr(pkce, "exchange", exchange)
    for _ in range(2):
        assert pkce.authorize(APP, APP.scopes, WHO) == GRANT
    assert seen[0]["state"] != seen[1]["state"]
    assert seen[0]["code_challenge"] != seen[1]["code_challenge"]
    assert not any(capsys.readouterr())


def test_timeout_port_busy_and_denial():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(AuthError, match="port"):
            pkce.authorize(replace(APP, port=listener.getsockname()[1]), APP.scopes)
        with pytest.raises(AuthError, match="timed out"):
            pkce._listen(listener, "host", "ok", time.monotonic() + 0.01)
        with socket.create_connection(listener.getsockname()) as sock:
            sock.sendall(b"GET /callback?error=access_denied&state=ok HTTP/1.1\r\nHost: host\r\n\r\n")
            with pytest.raises(AuthError, match="denied"):
                pkce._listen(listener, "host", "ok", time.monotonic() + 1)


class Vault(dict):
    put = dict.__setitem__
    delete = dict.__delitem__


@pytest.fixture
def vault(tmp_config_dir, monkeypatch):
    store = Vault()
    monkeypatch.delenv("GC_TOKEN", raising=False)
    monkeypatch.setattr("gitcode_cli.oauth_registration.REGISTRATION", APP)
    monkeypatch.setattr(accounts, "_backend", lambda: store)
    monkeypatch.setattr(pkce, "authorize", lambda app, scopes, expected=None: replace(GRANT, scopes=scopes))
    monkeypatch.setattr(accounts, "verify_oauth_identity", lambda token: WHO)
    return store


def test_account_lifecycle(vault, monkeypatch):
    runner = CliRunner()

    def auth(*args):
        result = runner.invoke(main, ["auth", *args])
        assert result.exit_code == 0, result.output
        return result.output

    config.save_config({"token": "legacy-pat"})
    auth("login", "-w", "-s", "repo")
    assert "OAuth" in auth("status")
    assert "synthetic" not in json.dumps(config.load_config())
    assert "repo" in next(iter(vault.values()))
    auth("refresh", "-r", "repo", "-s", "issue")
    assert "issue" in next(iter(vault.values()))
    auth("refresh", "--reset-scopes")
    assert "issue" not in next(iter(vault.values()))
    for args in [["auth", "token"], ["auth", "setup-git"], ["repo", "view", "owner/repo"]]:
        result = runner.invoke(main, args)
        assert result.exit_code == 1 and "OAuth" in result.output
    auth("switch", "--legacy")
    assert auth("token") == "legacy-pat\n"
    auth("switch")
    monkeypatch.setenv("GC_TOKEN", "env-pat")
    assert auth("token") == "env-pat\n"
    assert runner.invoke(main, ["--token", "flag-pat", "auth", "token"]).output == "flag-pat\n"
    for action in ("switch", "logout", "refresh"):
        assert runner.invoke(main, ["auth", action]).exit_code == 1
    monkeypatch.delenv("GC_TOKEN")
    assert '"error"' in auth("status", "--no-refresh", "--active", "--json", "hosts")
    auth("logout")
    assert not vault
    assert runner.invoke(main, ["auth", "token"]).exit_code == 1


def test_concurrent_renewal(vault, monkeypatch):
    accounts.login(APP, APP.scopes, None)
    ref = config.load_config()["oauth_accounts"]["alice"]
    calls = []

    def exchange(form, scopes, expected):
        assert form == {"grant_type": "refresh_token", "refresh_token": GRANT.refresh}
        calls.append(expected)
        return replace(GRANT, refresh="rotated", expires=time.time() + 3600)

    monkeypatch.setattr(pkce, "exchange", exchange)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: accounts.verified_login("alice", ref, False), range(2))) == ["alice"] * 2
    assert calls == [WHO]
    assert "rotated" in next(iter(vault.values()))


def test_failed_renewal_and_storage(vault, monkeypatch):
    accounts.login(APP, APP.scopes, None)
    before = vault.copy()

    def fail(*args):
        raise AuthError("synthetic-sensitive")

    monkeypatch.setattr(pkce, "exchange", fail)
    result = CliRunner().invoke(main, ["auth", "status", "--json", "hosts"])
    assert "error" in result.output and "synthetic" not in result.output
    assert before == vault
    monkeypatch.setattr(accounts, "_backend", fail)
    with pytest.raises(AuthError):
        accounts.login(APP, APP.scopes, None)
    assert before == vault


def test_relogin_preserves_previous_on_failure(vault, monkeypatch):
    accounts.login(APP, APP.scopes, "ssh")
    before = vault.copy()
    other = replace(GRANT, identity=OAuthIdentity("other", WHO.login))
    monkeypatch.setattr(pkce, "authorize", lambda *_: other)
    with pytest.raises(AuthError, match="identity"):
        accounts.login(APP, APP.scopes, None)
    assert before == vault

    def fail(_):
        raise OSError

    monkeypatch.setattr(pkce, "authorize", lambda *_: replace(GRANT, access="replacement"))
    monkeypatch.setattr(accounts, "save_config", fail)
    with pytest.raises(OSError):
        accounts.login(APP, APP.scopes, None)
    assert before == vault
