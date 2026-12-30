from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from .config import get_setting, program_args
from .repo import parse_resource_url, validate_gitcode_repo

if TYPE_CHECKING:
    from .services import PullRequestService


def require_prompt(hint: str = "Supply the required options explicitly.") -> None:
    if get_setting("prompt") == "disabled":
        raise click.ClickException(f"Interactive prompts are disabled. {hint}")


def confirm(text: str, **options: Any) -> bool:
    require_prompt()
    return click.confirm(text, **options)


def prompt_if_missing(value: str | None, prompt_text: str, hide_input: bool = False) -> str:
    """If value is None or empty, use click.prompt interactively."""
    if not value:
        require_prompt()
        return click.prompt(prompt_text, hide_input=hide_input)
    return value


def get_current_git_branch() -> str | None:
    """Get current git branch name, return None on failure."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError:
        return None


def get_default_git_branch() -> str | None:
    """Try to get remote default branch (e.g., origin/HEAD), return None on failure."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "origin/HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        branch = result.stdout.strip()
        if branch.startswith("origin/"):
            return branch[len("origin/") :]
        return branch
    except subprocess.CalledProcessError:
        return None


def read_body_file(path: str) -> str:
    """Read body content from a file."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise click.ClickException(f"Body file not found: {path}") from exc


def read_template_file(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise click.ClickException(f"Template file not found: {path}") from exc


def _run_program(key: str, args: list[str], target: str) -> None:
    env = {name: value for name, value in os.environ.items() if name != "GC_TOKEN"}
    try:
        subprocess.run([*args, target], env=env, check=True)
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise click.ClickException(f"Unable to run the configured {key}.") from None


def edit_text(text: str | None = None) -> str | None:
    """Preserve Click defaults unless an editor was explicitly configured."""
    args = program_args("editor", get_setting("editor"))
    if not args:
        return click.edit() if text is None else click.edit(text)
    with tempfile.TemporaryDirectory(prefix="gc-edit-") as directory:
        path = Path(directory) / "body.txt"
        initial = text or ""
        path.write_text(initial, encoding="utf-8")
        _run_program("editor", args, str(path))
        try:
            edited = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise click.ClickException("Unable to read the edited text.") from None
        return edited if edited != initial else None


def open_in_browser(url: str) -> None:
    """Open URL with the configured browser or the platform default."""
    args = program_args("browser", get_setting("browser"))
    if not args:
        webbrowser.open(url)
        return
    if not url.startswith(("https://", "http://")) or not url.isprintable():
        raise click.ClickException("Expected an HTTP or HTTPS URL.")
    _run_program("browser", args, url)


def safe_number(item: Any, fallback: int | str) -> int | str:
    if isinstance(item, dict):
        if "number" in item and item["number"] is not None:
            return item["number"]
        if "iid" in item and item["iid"] is not None:
            return item["iid"]
    return fallback


# --- Issue / PR identifier resolvers ---


def parse_issue_url(url: str) -> tuple[str, str, str] | None:
    """Parse an issue URL into (owner, repo, number). Returns None if not a match."""
    target = parse_resource_url(url, "issue")
    if target:
        host, owner, repo, number = target
        return *validate_gitcode_repo(host, owner, repo), number
    return None


def parse_pr_url(url: str) -> tuple[str, str, str] | None:
    """Parse a PR URL into (owner, repo, number). Returns None if not a match."""
    target = parse_resource_url(url, "pr")
    if target:
        host, owner, repo, number = target
        return *validate_gitcode_repo(host, owner, repo), number
    return None


def resolve_issue_arg(identifier: str):
    """Resolve an issue identifier (number or URL) into (owner, repo, number).

    Returns (None, None, number) if it's just a number, or (owner, repo, number) if a URL.
    """
    url_result = parse_issue_url(identifier)
    if url_result:
        return url_result
    return None, None, identifier


def require_issue_number(identifier: str) -> str:
    url_result = parse_issue_url(identifier)
    if url_result:
        return url_result[2]
    if identifier.isdigit():
        return identifier
    raise click.ClickException("Issue identifier must be a number or a valid issue URL.")


def resolve_pr_arg(identifier: str, owner: str, repo: str, service: PullRequestService) -> tuple[str, str, str]:
    """Resolve a PR identifier (number, URL, or branch) into (owner, repo, number).

    Returns (owner, repo, number). If branch is given, queries the API to find the PR.
    Raises click.ClickException if not found.
    """
    url_result = parse_pr_url(identifier)
    if url_result:
        return url_result

    if identifier.isdigit():
        return owner, repo, identifier

    items = service.list(owner, repo, state="open", head=identifier)
    for item in items:
        head_ref = item.get("head", {}).get("ref", "")
        if head_ref == identifier:
            return owner, repo, str(item["number"])

    raise click.ClickException(f"No open pull request found for branch '{identifier}'.")


def safe_echo(message: str | None = None, err: bool = False) -> None:
    try:
        click.echo(message, err=err)
    except UnicodeEncodeError:
        stream = sys.stderr if err else sys.stdout
        encoding = stream.encoding or "utf-8"
        encoded = (message or "").encode(encoding, errors="replace").decode(encoding, errors="replace")
        click.echo(encoded, err=err)
