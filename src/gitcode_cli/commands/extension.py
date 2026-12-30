"""Run trusted local scripts only. Keep GitCode downloads outside executable storage."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

import click

from .. import config
from ..helptext import GCSectionGroup, set_gc_help
from ..services.files import FileService
from ..services.search import SearchService
from ..utils import open_in_browser, safe_echo
from ._listing_output import listing_options, render_listing, selected_fields
from ._search_filters import values
from .search import _FIELDS, _project


@contextmanager
def storage_errors():
    try:
        yield
    except OSError as exc:
        raise click.ClickException(f"Local command operation failed: {exc.strerror}") from None


def _check_private(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not valid or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022)):
        raise click.ClickException("Refusing unsafe local command storage.")


def command_dir(*, create: bool = False) -> Path:
    root = config.CONFIG_DIR / "commands"
    for path in (config.CONFIG_DIR, root):
        try:
            if create:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
            _check_private(path, directory=True)
        except FileNotFoundError:
            if create:
                raise
            break
        except OSError:
            raise click.ClickException("Cannot access local command storage.") from None
    return root


def _valid(name: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}", name))


def installed_extension(name: str) -> Path | None:
    if not _valid(name) or os.name != "posix":
        return None
    path = command_dir() / f"gh-{name}"
    try:
        _check_private(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise click.ClickException("Cannot access local extension.") from None
    return path


@click.group("extension", cls=GCSectionGroup, help="Manage local scripts and review GitCode extensions.")
def extension_group() -> None:
    pass


_MAX_SCRIPT = 1024 * 1024
_REPO = re.compile(r"([A-Za-z0-9][A-Za-z0-9_-]{0,99})/gh-([A-Za-z0-9][A-Za-z0-9_-]{0,99})")


def _script(data: bytes) -> bytes:
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        text = ""
    if (
        len(data) > _MAX_SCRIPT
        or not text.startswith("#!/")
        or any(not c.isprintable() and c not in "\r\n\t" for c in text)
    ):
        raise click.ClickException("Expected a UTF-8 script with a shebang, at most 1 MiB, without control characters.")
    return data


def _fetch(ctx: click.Context, owner: str, name: str, pin: str | None) -> bytes:
    repo = f"gh-{name}"
    service = FileService(ctx.obj["app"].client())
    item = service.get(owner, repo, repo, **({"ref": pin} if pin else {}))
    if (
        not isinstance(item, dict)
        or item.get("type") != "file"
        or item.get("path") != repo
        or item.get("encoding") != "base64"
        or item.get("truncated")
        or not isinstance(item.get("content"), str)
        or len(item["content"]) > 2 * _MAX_SCRIPT
    ):
        raise click.ClickException("Expected one complete, base64-encoded GitCode script at the repository root.")
    try:
        data = base64.b64decode(item["content"].replace("\n", "").replace("\r", ""), validate=True)
    except ValueError:
        raise click.ClickException("Invalid GitCode file encoding.") from None
    if item.get("size", len(data)) != len(data):
        raise click.ClickException("Incomplete GitCode file.")
    return _script(data)


def _review(name: str) -> tuple[str, str | None] | None:
    if not _valid(name):
        return None
    folder = command_dir() / f"review-{name}"
    try:
        _check_private(folder, directory=True)
    except FileNotFoundError:
        return None
    manifest = folder / "source.json"
    _check_private(manifest)
    _check_private(folder / f"gh-{name}")
    try:
        source = json.loads(manifest.read_text(encoding="utf-8"))
    except ValueError:
        source = None
    if isinstance(source, dict) and isinstance(source.get("owner"), str) and "pin" in source:
        owner, pin = source["owner"], source["pin"]
        if _valid(owner) and (pin is None or isinstance(pin, str) and re.fullmatch("[0-9a-fA-F]{40}", pin)):
            return owner, pin
    raise click.ClickException("Invalid extension source record.")


def _download(ctx, owner, name, pin, *, dry_run=False, force=False):
    previous = _review(name)
    if previous and previous != (owner, pin):
        raise click.ClickException("Remove the existing copy before changing its source or pin.")
    data = _fetch(ctx, owner, name, pin)
    root = command_dir(create=not dry_run)
    folder = root / f"review-{name}"
    target = folder / f"gh-{name}"
    if previous and not force and target.read_bytes() == data:
        safe_echo(f"gh-{name}: up to date")
        return
    if dry_run:
        safe_echo(f"gh-{name}: update available")
        return
    with tempfile.TemporaryDirectory(dir=root) as stage:
        staged = Path(stage) / "review"
        staged.mkdir(mode=0o700)
        copy = staged / target.name
        copy.write_bytes(data)
        copy.chmod(0o600)
        if previous:
            copy.replace(target)
        else:
            (staged / "source.json").write_text(json.dumps({"owner": owner, "pin": pin}), encoding="utf-8")
            staged.rename(folder)
    safe_echo(f"Saved {owner}/gh-{name} for review only (execution disabled): {target}")


def _discover(ctx, query, limit, owner=(), licenses=(), sort="stars", order="desc"):
    owners, allowed = values(owner), values(licenses)

    def matches(item):
        full = item.get("full_name")
        if not isinstance(full, str) or not _REPO.fullmatch(full):
            return False
        license_name = item.get("license")
        if isinstance(license_name, dict):
            license_name = license_name.get("spdx_id") or license_name.get("name")
        return (not owners or full.split("/")[0].casefold() in owners) and (
            not allowed or str(license_name or "").casefold() in allowed
        )

    sort_key = {"stars": "stars_count", "updated": "last_push_at", "forks": "forks_count"}.get(sort)
    rows = SearchService(ctx.obj["app"].client()).search(
        "repositories", query.strip() or "gh-", limit, matches=matches, sort=sort_key, order=order if sort_key else None
    )
    return [_project("repositories", row) for row in rows]


@storage_errors()
def _show_results(rows, single=False):
    for row in rows:
        owner, repo = row["fullName"].split("/")
        source = _review(repo[3:])
        status = "review only" if source and source[0] == owner else ""
        description = "".join(c if c.isprintable() else " " for c in str(row["description"] or ""))
        safe_echo(("\n" if single else "\t").join(filter(None, [status, row["fullName"], description])))


@extension_group.command("search")
@click.argument("query", default="")
@click.option("--owner", multiple=True, help="Filter by GitCode owner.")
@click.option("--license", "licenses", multiple=True, help="Filter by license.")
@click.option("-L", "--limit", type=click.IntRange(1, 2000), default=30, show_default=True)
@click.option("--sort", type=click.Choice(["stars", "forks", "updated", "best-match"]), default="stars")
@click.option("--order", type=click.Choice(["asc", "desc"]), default="desc")
@click.option("-w", "--web", is_flag=True, help="Open a keyword search on GitCode.")
@listing_options
@click.pass_context
def search(ctx, query, owner, licenses, limit, sort, order, web, json_fields, jq_query, template):
    """Find GitCode repositories named gh-*. Results do not establish trust."""
    fields = selected_fields(json_fields, _FIELDS["repositories"], jq_query, template)
    if web:
        if owner or licenses or fields or sort != "stars" or order != "desc" or limit != 30:
            raise click.UsageError("--web only supports a keyword.")
        open_in_browser("https://gitcode.com/search?" + urlencode({"q": query.strip() or "gh-"}))
        return
    rows = _discover(ctx, query, limit, owner, licenses, sort, order)
    render_listing(rows, fields, jq_query, template, _show_results)


set_gc_help(search, gc_json_fields=list(_FIELDS["repositories"]))


@extension_group.command("browse")
@click.option("-s", "--single-column", is_flag=True, help="Print each field on a separate line.")
@click.option("--debug", is_flag=True, help="Print result counts to stderr without recording queries or credentials.")
@click.pass_context
def browse(ctx, single_column, debug):
    """Browse top GitCode candidates read-only. Use install explicitly after review."""
    query = ""
    while True:
        rows = _discover(ctx, query, 30)
        if debug:
            safe_echo(f"GitCode: {len(rows)} candidate(s)", err=True)
        _show_results(rows, single_column)
        if not (sys.stdin.isatty() and sys.stdout.isatty()) or config.get_setting("prompt") == "disabled":
            return
        query = click.prompt("Search GitCode (? for help, q to quit)", default="q").strip()
        if query == "q":
            return
        if query == "?":
            safe_echo("Enter a keyword to search. Review the repository before using extension install --trust-source.")
            query = ""


@extension_group.command("create")
@click.argument("name")
@storage_errors()
def create(name: str) -> None:
    """Create a local shell script skeleton, without running git or the script."""
    name = name.removeprefix("gh-")
    if not _valid(name):
        raise click.UsageError("Expected a short extension name.")
    folder = Path(f"gh-{name}")
    folder.mkdir(mode=0o700)
    script = folder / folder.name
    with script.open("x", encoding="utf-8") as output:
        output.write(f"#!/bin/sh\nset -eu\nprintf '%s\\n' 'Hello from {folder.name}'\n")
    script.chmod(0o700)
    safe_echo(f"Created {script}")


@extension_group.command("install")
@click.argument("repository")
@click.option("--force", is_flag=True, help="Replace the installed copy.")
@click.option("--pin", help="Pin a GitCode review copy to a full 40-hex commit ID.")
@click.option("--trust-source", is_flag=True, help="Explicitly trust this GitCode repository for review downloads.")
@click.pass_context
@storage_errors()
def install(ctx: click.Context, repository: str, force: bool, pin: str | None, trust_source: bool) -> None:
    """Copy a trusted local script or download OWNER/gh-NAME for review only.

    Local directories: . or ./gh-NAME or an absolute path. Local scripts run with
    your privileges when invoked. GitCode downloads cannot run as commands.
    """
    if not (repository in (".", "..") or repository.startswith(("./", "../", "/"))):
        match = _REPO.fullmatch(repository.removeprefix("https://gitcode.com/"))
        if not match or not trust_source:
            raise click.UsageError("GitCode requires OWNER/gh-NAME and explicit --trust-source.")
        if pin is not None and not re.fullmatch("[0-9a-fA-F]{40}", pin):
            raise click.UsageError("--pin requires a full GitCode commit ID.")
        owner, name = match.groups()
        if installed_extension(name) or (_review(name) and not force):
            raise click.ClickException("Already installed. Remove local scripts before downloading a review copy.")
        _download(ctx, owner, name, pin, force=force)
        return
    if pin is not None or trust_source or os.name != "posix":
        raise click.UsageError("Local scripts require POSIX and do not accept --pin or --trust-source.")
    folder = Path(repository).absolute()
    if not folder.name.startswith("gh-") or not _valid(folder.name[3:]) or folder.is_symlink():
        raise click.UsageError("Expected a local gh-NAME directory, not a link.")
    source = folder / folder.name
    if source.is_symlink() or not source.is_file() or not os.access(source, os.X_OK):
        raise click.ClickException("Expected a regular executable named after the directory.")
    root = command_dir(create=True)
    target = root / folder.name
    if _review(folder.name[3:]):
        raise click.ClickException("Remove the review copy before installing a trusted local script.")
    if installed_extension(folder.name[3:]) and not force:
        raise click.ClickException("Already installed; use --force to replace.")
    # Pin a snapshot, so changing a checkout cannot silently change the command.
    with tempfile.TemporaryDirectory(dir=root) as stage:
        copy = Path(stage) / folder.name
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src, copy.open("xb") as dst:
            dst.write(_script(src.read(_MAX_SCRIPT + 1)))
        copy.chmod(0o700)
        if force:
            copy.replace(target)
        else:
            os.link(copy, target)
    safe_echo(f"Installed {folder.name}")


@extension_group.command("upgrade")
@click.argument("name", required=False)
@click.option("--all", "all_names", is_flag=True, help="Check all GitCode review copies.")
@click.option("--dry-run", is_flag=True, help="Report changes without writing.")
@click.option("--force", is_flag=True, help="Refresh even unchanged copies. Pins remain in effect.")
@click.pass_context
@storage_errors()
def upgrade(ctx, name, all_names, dry_run, force):
    """Refresh review copies only from their explicitly trusted GitCode sources."""
    if (name is not None) == all_names:
        raise click.UsageError("Choose one name or --all.")
    names = sorted(path.name[7:] for path in command_dir().glob("review-*")) if all_names else [name]
    for short in names:
        source = _review(short)
        if not source:
            raise click.ClickException("No GitCode review copy. For trusted local scripts use install --force.")
        owner, pin = source
        if pin and not force:
            safe_echo(f"gh-{short}: pinned at {pin}")
            continue
        _download(ctx, owner, short, pin, dry_run=dry_run, force=force)


@extension_group.command("list")
@storage_errors()
def list_extensions() -> None:
    """List installed local commands and non-executable GitCode copies."""
    for path in sorted(command_dir().glob("gh-*")):
        if installed_extension(path.name[3:]):
            safe_echo(path.name)
    for folder in sorted(command_dir().glob("review-*")):
        source = _review(folder.name[7:])
        if source:
            owner, pin = source
            safe_echo(f"{owner}/gh-{folder.name[7:]}\t{pin or 'default branch'}\treview only")


@extension_group.command("remove")
@click.argument("name")
@storage_errors()
def remove(name: str) -> None:
    """Remove the installed copy by short name."""
    if _review(name):
        folder = command_dir() / f"review-{name}"
        (folder / f"gh-{name}").unlink()
        (folder / "source.json").unlink()
        folder.rmdir()
        safe_echo(f"Removed gh-{name}")
        return
    path = installed_extension(name)
    if not path:
        raise click.ClickException("Extension not installed.")
    path.unlink()
    safe_echo(f"Removed {path.name}")


@extension_group.command("exec", context_settings={"allow_interspersed_args": False})
@click.argument("name")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
def execute(ctx: click.Context, name: str, args: tuple[str, ...]) -> None:
    """Run an installed command by short name and forward its arguments."""
    path = installed_extension(name)
    if not path:
        raise click.ClickException("Extension not installed.")
    env = {key: value for key, value in os.environ.items() if key not in {"GC_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"}}
    try:
        code = subprocess.call([str(path), *args], env=env)
    except OSError as exc:
        raise click.ClickException(f"Cannot execute extension: {exc.strerror}") from None
    ctx.exit(code if code >= 0 else 128 - code)


extension_group.add_command(list_extensions, "ls")
extension_group.add_command(remove, "uninstall")
