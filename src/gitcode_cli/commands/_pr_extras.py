"""Preflight and sequence non-atomic PR uploads and organization board changes."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager

import click

from ..errors import GCError
from ..json_projection import json_number
from ..pr_update_plan import MAX_PR_NUMBER
from ..repo import is_single_ref, resolve_repo
from ..repo_read import validate_target
from ..utils import parse_pr_url

attachment = click.option(
    "--attach",
    multiple=True,
    metavar="FILE",
    help="Upload files and append Markdown links. Uploads may survive a failed PR write.",
)


def checked_target(app, repo_name, identifier=None):
    """Do not send local file contents or board mutations to a guessed origin."""
    url = parse_pr_url(identifier) if identifier else None
    names = [resolve_repo(value) for value in (repo_name, app.repo) if value]
    if url:
        names.append(url[:2])
    if "" in (repo_name, app.repo) or not names or len(set(names)) != 1:
        raise click.UsageError("Specify a single explicit GitCode target with -R OWNER/REPO or a PR URL.")
    owner, repo = names[0]
    validate_target(owner, repo, None)
    if not app.token:
        raise click.ClickException("GitCode authentication is required for uploads or project changes.")
    number = json_number(url[2] if url else identifier)
    if identifier is not None and not (number and 1 <= number <= MAX_PR_NUMBER):
        raise click.UsageError("Use a positive PR number or URL with --attach and project options.")
    return owner, repo, number


def _check_identity(item, owner, repo, number):
    if not isinstance(item, dict) or json_number(item.get("number")) != number:
        raise GCError("Unable to confirm the PR number before attaching files or updating projects.")
    if "html_url" in item and (
        not isinstance(item["html_url"], str) or parse_pr_url(item["html_url"]) != (owner, repo, str(number))
    ):
        raise GCError("PR URL conflicts with the selected target.")
    base = item.get("base")
    source = base.get("repo") if isinstance(base, dict) else None
    if isinstance(source, dict) and any(
        source.get(key, f"{owner}/{repo}") != f"{owner}/{repo}" for key in ("full_name", "full_path")
    ):
        raise GCError("PR base repository conflicts with the selected target.")
    return item


def checked_pr(service, owner, repo, number):
    return _check_identity(service.get(owner, repo, number), owner, repo, number)


def check_create(title, base, head, labels):
    if not title.strip() or not is_single_ref(base) or not is_single_ref(head.split(":")[-1]) or base == head:
        raise click.UsageError("Use a nonempty title and distinct valid source and target branches.")
    if any(not part.strip() for label in labels or () for part in label.split(",")):
        raise click.UsageError("Label names must not be empty.")


class PRExtras:
    def __init__(self, service, owner, repo, paths, token, add=(), remove=()):
        self.service = service
        self.owner = owner
        self.repo = repo
        self.paths = paths
        self.uploaded = False
        self.append_to: int | None = None
        self.projects: Callable[[int], None] | None = None
        if add or remove:
            from ..services.project_links import prepare_projects  # noqa: PLC0415

            self.projects = prepare_projects(token, owner, repo, "pr", add, remove)

    def append(self, body: str | None) -> str | None:
        if not self.paths:
            return body
        from ..services.attachments import attach_files  # noqa: PLC0415

        result = attach_files(self.service.client, self.owner, self.repo, body or "", self.paths)
        self.uploaded = True
        if self.append_to is not None:
            current = checked_pr(self.service, self.owner, self.repo, self.append_to)
            if current.get("body") != body:
                raise GCError("Description changed during upload; refusing to replace it.")
        return result

    def link_creation(self, item):
        if self.projects is None:
            return
        number = json_number(item.get("number")) if isinstance(item, dict) else None
        if number:
            try:
                _check_identity(item, self.owner, self.repo, number)
            except GCError:
                raise GCError(
                    "PR creation identity unconfirmed. No project update attempted; inspect the repository."
                ) from None
        self.link(number, changed=True)

    @contextmanager
    def writing(self):
        try:
            yield
        except Exception as exc:
            if not self.uploaded:
                raise
            raise click.ClickException(
                "Files uploaded, but the PR operation was not confirmed. Inspect the PR and uploads before retrying; "
                "no files were deleted or uploaded again."
            ) from exc

    def link(self, number, *, changed: bool):
        if self.projects is None:
            return
        value = json_number(number)
        if not value or value > MAX_PR_NUMBER:
            raise GCError("PR may have been created, but its number was not confirmed. No project update attempted.")
        try:
            self.projects(value)
        except Exception as exc:
            prefix = "Files were uploaded. " if self.uploaded else ""
            prefix += f"PR #{value} was written. " if changed else ""
            raise click.ClickException(
                prefix + f"Project changes for PR #{value} may be incomplete. Inspect the boards before retrying."
            ) from exc
