from __future__ import annotations

import os
import sys

import click

from .. import config, oauth_registration
from ..config import LEGACY, Accounts, edit_accounts, get_token, load_config, valid_login
from ..context import AppContext
from ..errors import APIError, GCError, NetworkError
from ..formatters import output_result
from ..git_credential import install_helper
from ..helptext import GCSectionGroup, set_gc_help
from ..services import UserService
from ..utils import open_in_browser, require_prompt, safe_echo
from .config import gitcode_host


def _override(ctx: click.Context) -> tuple[str, str] | None:
    explicit = ctx.find_root().params.get("token")
    if explicit:
        return "--token", explicit
    env_token = os.environ.get("GC_TOKEN")
    return ("GC_TOKEN", env_token) if env_token else None


def _require_local(ctx: click.Context) -> None:
    override = _override(ctx)
    if override:
        raise click.ClickException(f"{override[0]} overrides saved accounts. Remove the override first.")


def _verified_login(token: str) -> str:
    # Use only the supplied credential, not the process default, for this lookup.
    client = AppContext(token=token, repo=None).client()
    try:
        user = UserService(client).current()
    except (APIError, NetworkError):
        # Upstream errors can contain credentials or untrusted response bodies.
        raise click.ClickException("Unable to verify authentication with GitCode.") from None
    finally:
        client.close()
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not valid_login(login) or token in login:
        raise click.ClickException("Unable to verify authentication with GitCode.")
    return login


_OAUTH = "OAuth (system credential store)"


def _oauth_accounts():
    # Importing the native vault loads ctypes. Keep offline CLI startup and PAT paths independent.
    from .. import oauth_accounts  # noqa: PLC0415

    return oauth_accounts


def _status_rows(ctx: click.Context, only_active: bool) -> list[tuple[str, str | None, str, bool]]:
    override = _override(ctx)
    if override:
        return [(override[0], None, override[1], True)]
    accounts = Accounts.from_config(load_config())
    return [
        (
            _OAUTH if name in accounts.oauth else str(config.CONFIG_PATH),
            name,
            accounts.oauth[name] if name in accounts.oauth else accounts.tokens[name],
            name == accounts.active,
        )
        for name in sorted(accounts.names, key=lambda key: (key != accounts.active, key))
        if not only_active or name == accounts.active
    ]


def _structured_auth_status(rows: list[tuple[str, str | None, str, bool]], no_refresh: bool) -> dict:
    entries = []
    for source, name, token, active in rows:
        saved_login = name if name is not None and name != LEGACY else ""
        entry = {"host": "gitcode.com", "active": active, "tokenSource": source, "login": saved_login}
        try:
            if source == _OAUTH:
                if not oauth_registration.REGISTRATION:
                    raise click.ClickException("OAuth is unavailable in this build.")
                login = _oauth_accounts().verified_login(saved_login, token, no_refresh)
            else:
                login = _verified_login(token)
            if saved_login and saved_login != login:
                raise click.ClickException("Saved account no longer matches the authenticated identity.")
        except GCError:
            entry.update(state="error", error="OAuth verification failed. Run `gc auth login --web` again.")
        except click.ClickException as exc:
            entry.update(state="error", error=exc.message)
        else:
            entry.update(state="success", login=login)
        entries.append(entry)
    return {"hosts": {"gitcode.com": entries} if entries else {}}


@click.group("auth", cls=GCSectionGroup, help="Authenticate gc with GitCode.")
def auth_group() -> None:
    pass


def _web_token() -> str:
    require_prompt("Use auth login --with-token instead.")
    url = "https://gitcode.com/setting/token-classic"
    safe_echo(f"Create a personal access token at {url}, then paste it below.", err=True)
    open_in_browser(url)
    value = click.prompt("New GitCode token", hide_input=True, err=True).strip()
    if not value or not value.isprintable() or any(c.isspace() for c in value):
        raise click.ClickException("Expected one non-empty token.")
    return value


def _scopes(values: tuple[str, ...]) -> set[str]:
    scopes = {item.strip() for value in values for item in value.split(",")}
    if any(not s or not s.isascii() or not s.replace("_", "").isalnum() for s in scopes):
        raise click.UsageError("Expected comma-separated GitCode scopes.")
    return scopes


@auth_group.command(
    "refresh",
    help="Replace the active saved PAT with a new one for the same GitCode login. "
    "Manage scopes and expiration on the website. The previous PAT is not revoked.",
)
@gitcode_host("--hostname", expose_value=False)
@click.option("--insecure-storage", is_flag=True, expose_value=False, help="Use the existing private plaintext file.")
@click.option("-s", "--scopes", multiple=True, hidden=not oauth_registration.REGISTRATION)
@click.option("-r", "--remove-scopes", multiple=True, hidden=not oauth_registration.REGISTRATION)
@click.option("--reset-scopes", is_flag=True, hidden=not oauth_registration.REGISTRATION)
@click.pass_context
def auth_refresh(
    ctx: click.Context, scopes: tuple[str, ...], remove_scopes: tuple[str, ...], reset_scopes: bool
) -> None:
    _require_local(ctx)
    before = Accounts.from_config(load_config())
    name = before.active
    if name and name in before.oauth:
        if not oauth_registration.REGISTRATION:
            raise click.ClickException("OAuth is unavailable in this build.")
        _oauth_accounts().reauthorize(
            oauth_registration.REGISTRATION,
            name,
            before.oauth[name],
            _scopes(scopes),
            _scopes(remove_scopes),
            reset_scopes,
        )
        safe_echo("Updated OAuth authorization.")
        return
    if scopes or remove_scopes or reset_scopes:
        raise click.UsageError("Manage PAT scopes on GitCode.")
    old = before.require(name)
    assert name is not None
    login = _verified_login(old) if name == LEGACY else name
    token = _web_token()
    if _verified_login(token) != login:
        raise click.ClickException("New token belongs to another login; no changes were saved.")
    with edit_accounts() as accounts:
        if accounts.active != name or accounts.tokens.get(name) != old:
            raise click.ClickException("Saved credentials changed; retry the operation.")
        accounts.tokens[name] = token
    safe_echo("Updated the saved token. Revoke the old token on GitCode when it is no longer in use.")


@auth_group.command("login", short_help="Authenticate with a GitCode token", help="Authenticate with a GitCode token.")
@gitcode_host("--hostname", expose_value=False)
@click.option("-w", "--web", is_flag=True, help="Open GitCode's PAT page, then verify a pasted token. No device flow.")
@click.option("-s", "--scopes", multiple=True, hidden=not oauth_registration.REGISTRATION)
@click.option("-p", "--git-protocol", type=click.Choice(["https", "ssh"]), help="Save gitcode.com protocol preference.")
@click.option("--insecure-storage", is_flag=True, expose_value=False, help="Use plaintext storage (always used by gc).")
@click.option("--skip-ssh-key", is_flag=True, expose_value=False, help="Skip SSH setup (gc never uploads keys).")
@click.option("--with-token", is_flag=True, help="Read token from stdin.")
@click.option("--account", is_flag=True, help="Verify this token and save it under its GitCode login.")
@click.pass_context
def auth_login(
    ctx: click.Context, git_protocol: str | None, with_token: bool, account: bool, web: bool, scopes: tuple[str, ...]
) -> None:
    if web and with_token:
        raise click.UsageError("Specify only one of --web or --with-token.")
    if web and oauth_registration.REGISTRATION:
        app = oauth_registration.REGISTRATION
        name = _oauth_accounts().login(app, app.scopes | _scopes(scopes), git_protocol)
        safe_echo(f"OAuth authentication saved for {name}.")
        if override := _override(ctx):
            safe_echo(f"Note: {override[0]} still overrides saved accounts.", err=True)
        return
    if scopes:
        raise click.UsageError("Scope selection requires OAuth web login.")
    if web:
        token = _web_token()
        account = True
    elif with_token:
        token = sys.stdin.read().strip()
        if not token:
            raise click.ClickException("No token provided on stdin.")
    else:
        require_prompt("Use --with-token.")
        token = click.prompt("GitCode token", hide_input=True).strip()
    if not token or not token.isprintable() or any(c.isspace() for c in token):
        raise click.ClickException("Expected one non-empty token.")
    name = _verified_login(token) if account else LEGACY
    with edit_accounts(git_protocol=git_protocol) as accounts:
        if name in accounts.oauth:
            raise click.ClickException("Log out of this OAuth account before saving a PAT for the same login.")
        accounts.tokens[name] = token
        accounts.active = name
    safe_echo(f"Authentication saved for {name}." if account else "Authentication saved.")
    override = _override(ctx)
    if override:
        safe_echo(f"Note: {override[0]} still overrides saved accounts.", err=True)


@auth_group.command("setup-git", help="Configure the global Git credential helper for https://gitcode.com only.")
@gitcode_host("--hostname")
@click.option("-f", "--force", is_flag=True, help="Allow setup before login. Requires --hostname.")
def auth_setup_git(host: bool, force: bool) -> None:
    if force and not host:
        raise click.UsageError("--force requires --hostname gitcode.com.")
    if not force:
        # An ephemeral CLI flag cannot be resolved by future Git processes.
        get_token()
    install_helper()
    safe_echo("Configured Git for https://gitcode.com.")


set_gc_help(
    auth_setup_git,
    gc_arguments_help=[
        "Overrides earlier credential helpers for this HTTPS host. Git reads GC_TOKEN or the active saved account "
        "at use time. Unnamed tokens require a GitCode identity lookup. No token is stored in Git configuration."
    ],
    gc_examples=["gc auth setup-git", "gc auth setup-git -h gitcode.com --force"],
)


@auth_group.command("switch", short_help="Select a saved account", help="With two accounts, switch to the other one.")
@gitcode_host("--hostname", expose_value=False)
@click.option("-u", "--user", help="Select this verified login.")
@click.option("--legacy", is_flag=True, help="Select the saved unnamed token.")
@click.pass_context
def auth_switch(ctx: click.Context, user: str | None, legacy: bool) -> None:
    if user is not None and legacy:
        raise click.UsageError("Specify exactly one of --user LOGIN or --legacy.")
    _require_local(ctx)
    name = LEGACY if legacy else user
    with edit_accounts() as accounts:
        if name is None:
            if len(accounts.names) != 2 or accounts.active is None:
                raise click.UsageError("Select an account with --user LOGIN or --legacy.")
            name = next(key for key in accounts.names if key != accounts.active)
        if name not in accounts.oauth:
            accounts.require(name)
        accounts.active = name
    safe_echo(f"Switched to {name}.")


@auth_group.command(
    "logout", short_help="Remove saved authentication", help="Remove a locally saved token; does not revoke it."
)
@gitcode_host("--hostname", expose_value=False)
@click.option("--no-revoke", is_flag=True, expose_value=False, help="Local logout only (always true for PATs).")
@click.option("-u", "--user", help="Remove this saved login instead of the active account.")
@click.pass_context
def auth_logout(ctx: click.Context, user: str | None) -> None:
    _require_local(ctx)
    with edit_accounts() as accounts:
        if not accounts.names:
            raise click.ClickException("Not logged in.")
        name = user if user is not None else accounts.active
        if name and name in accounts.oauth:
            _oauth_accounts().forget(name, accounts.oauth.pop(name))
        else:
            accounts.require(name)
            assert name is not None
            del accounts.tokens[name]
        if accounts.active == name:
            accounts.active = None
    safe_echo("Logged out.")


@auth_group.command("status", short_help="Show authentication status", help="Show authentication status.")
@gitcode_host("--hostname", expose_value=False)
@click.option("--no-refresh", is_flag=True, help="Skip automatic renewal during verification.")
@click.option("-a", "--active", is_flag=True, help="Show only the effective account.")
@click.option(
    "--json", "json_fields", is_flag=False, flag_value="", default=None, help="Output JSON; available field: hosts."
)
@click.option("-q", "--jq", "jq_query", help="Filter JSON output using a jq expression. Requires --json.")
@click.option("-t", "--template", help="Format JSON using a Go template string. Requires --json.")
@click.pass_context
def auth_status(
    ctx: click.Context,
    active: bool,
    json_fields: str | None,
    jq_query: str | None,
    template: str | None,
    no_refresh: bool,
) -> None:
    if jq_query is not None and template is not None:
        raise click.UsageError("Specify only one of --jq or --template.")
    if json_fields is None and (jq_query is not None or template is not None):
        raise click.UsageError("--jq and --template require --json.")
    if json_fields is not None and json_fields.strip() != "hosts":
        raise click.UsageError("Available JSON fields:\n  hosts")
    rows = _status_rows(ctx, active)
    if json_fields is not None:
        output_result(
            _structured_auth_status(rows, no_refresh), "hosts", jq_query, template, default_formatter=lambda _: None
        )
        return
    safe_echo("gitcode.com")
    effective = any(is_active for _, _, _, is_active in rows)
    if not effective:
        safe_echo("  X Not logged in to GitCode")
        safe_echo("  - Use `gc auth switch --user LOGIN`, run `gc auth login` or set GC_TOKEN.")
    for source, name, _, is_active in rows:
        label = f" ({name})" if name is not None and name != LEGACY else ""
        safe_echo(f"  ✓ Logged in to GitCode{label}" if is_active else f"  - Saved account: {name}")
        safe_echo(f"  - Active account: {str(is_active).lower()}")
        safe_echo(f"  - Token source: {source}")
    if rows:
        safe_echo("  - API host: https://api.gitcode.com")
        if not _override(ctx):
            safe_echo(f"  - Git protocol preference: {config.get_setting('git_protocol')}")
    if os.environ.get("GC_GH_PROXY_ACTIVE") == "1":
        safe_echo("  - gh proxy: active; commands target GitCode, not GitHub")
        if not effective:
            raise click.exceptions.Exit(1)


set_gc_help(
    auth_status,
    gc_json_fields=["hosts"],
    gc_arguments_help=[
        "JSON output verifies listed accounts via GitCode and never includes tokens. "
        "Unavailable scopes and Git protocol are omitted. Authentication failures are reported "
        "in hosts with exit code 0; malformed configuration and output errors still fail."
    ],
    gc_examples=["gc auth status", "gc auth status --json hosts", "gc auth status --json hosts --jq '.hosts'"],
)


@auth_group.command("token", short_help="Print the active token", help="Print the active token.")
@gitcode_host("--hostname", expose_value=False)
@click.option("--no-refresh", is_flag=True, expose_value=False, help="PATs are never refreshed automatically.")
@click.option("-u", "--user", help="Print only this saved account's token (no fallback).")
@click.pass_context
def auth_token(ctx: click.Context, user: str | None) -> None:
    if user is not None:
        _require_local(ctx)
        token = Accounts.from_config(load_config()).require(user)
    else:
        token = get_token(ctx.find_root().params.get("token"))
    safe_echo(token)
