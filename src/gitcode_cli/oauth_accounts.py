"""Keep rotating token pairs in a single native credential, separate from PATs."""

from __future__ import annotations

import json
import math
import secrets
import time

from . import oauth_pkce as pkce
from .config import Accounts, account_lock, load_config, save_config, set_setting
from .errors import AuthError
from .oauth_account_selection import _selection
from .oauth_credential_store import OAuthCredentialStore, _check_token, _protected, _SecretBackend
from .oauth_identity import OAuthIdentity, verify_oauth_identity
from .oauth_pkce import Grant
from .oauth_registration import Registration


def _backend() -> _SecretBackend:
    return OAuthCredentialStore.system()._backend


def _key(ref: str) -> str:
    return "pygitcode/oauth/pkce/v1/gitcode.com/" + ref


def _read(store: _SecretBackend, ref: str, name: str) -> Grant:
    def decode() -> Grant:
        subject, login, access, refresh, expires, scopes = json.loads(store.get(_key(ref)))
        row = _selection(subject, login)
        if row.login != name or type(expires) not in (float, int) or not math.isfinite(expires):
            raise ValueError
        if not isinstance(scopes, list) or not all(isinstance(s, str) and s for s in scopes):
            raise ValueError
        who = OAuthIdentity(row.subject, row.login)
        _check_token(access, who)
        _check_token(refresh, who)
        return Grant(who, access, refresh, expires, frozenset(scopes))

    return _protected(decode)


def _write(store: _SecretBackend, ref: str, grant: Grant) -> None:
    who = grant.identity
    raw = json.dumps([who.subject, who.login, grant.access, grant.refresh, grant.expires, sorted(grant.scopes)])
    _protected(lambda: store.put(_key(ref), raw))


def forget(name: str, ref: str) -> None:
    store = _backend()
    _read(store, ref, name)
    _protected(lambda: store.delete(_key(ref)))


def login(app: Registration, scopes: frozenset[str], protocol: str | None) -> str:
    store = _backend()
    before = Accounts.from_config(load_config())
    grant = pkce.authorize(app, scopes)
    name = grant.identity.login
    with account_lock():
        data = load_config()
        accounts = Accounts.from_config(data)
        if accounts != before or name in accounts.tokens:
            raise AuthError("Saved accounts changed or a PAT uses this login. Check `gc auth status`.")
        ref = accounts.oauth.get(name)
        previous = _read(store, ref, name) if ref else None
        if previous and previous.identity != grant.identity:
            raise AuthError("GitCode OAuth account identity changed.")
        ref = ref or secrets.token_hex(16)
        accounts.oauth[name] = ref
        accounts.active = name
        accounts.update_config(data)
        if protocol:
            set_setting(data, "git_protocol", protocol, host=True)
        _write(store, ref, grant)
        try:
            save_config(data)
        except BaseException:
            if previous:
                _write(store, ref, previous)
            else:
                _protected(lambda: store.delete(_key(ref)))
            raise
    return name


def reauthorize(app: Registration, name: str, ref: str, add: set[str], remove: set[str], reset: bool) -> None:
    store = _backend()
    old = _read(store, ref, name)
    scopes = ((app.scopes if reset else old.scopes) | add) - remove
    if not scopes or add & remove:
        raise AuthError("Invalid OAuth scope change.")
    grant = pkce.authorize(app, scopes, old.identity)
    with account_lock():
        current = Accounts.from_config(load_config())
        if current.active != name or current.oauth.get(name) != ref or _read(store, ref, name) != old:
            raise AuthError("Saved credentials changed; retry the operation.")
        _write(store, ref, grant)


def verified_login(name: str, ref: str, no_refresh: bool) -> str:
    store = _backend()
    with account_lock(wait=30):
        if Accounts.from_config(load_config()).oauth.get(name) != ref:
            raise AuthError("Saved OAuth account changed.")
        grant = _read(store, ref, name)
        if grant.expires <= time.time() + 30 and not no_refresh:
            renewed = pkce.exchange(
                {"grant_type": "refresh_token", "refresh_token": grant.refresh}, grant.scopes, grant.identity
            )
            _write(store, ref, renewed)
            return name
        if grant.expires > time.time() and verify_oauth_identity(grant.access) == grant.identity:
            return name
    raise AuthError("GitCode OAuth identity unavailable. Run `gc auth login --web` again.")
