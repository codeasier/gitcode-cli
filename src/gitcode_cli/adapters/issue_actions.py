"""Repository-bound preflight checks for additional issue writes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import click

from ..errors import GCError
from ..json_projection import json_number
from ..services import IssueService, RepoService
from ..services.issue_comments import _canonical_owner, _verify_repository
from ..utils import safe_echo


def verify_issue(item: Any, owner: str, repo: str, number: str | None = None) -> int:
    actual = json_number(item.get("number")) if isinstance(item, dict) else None
    if not actual or (number is not None and str(actual) != number):
        raise click.ClickException("GitCode did not confirm the requested issue.")
    if item.get("html_url"):
        url = item["html_url"]
        if isinstance(url, str) and url.startswith("https://api.gitcode.com/"):
            item = {**item, "html_url": url.replace("https://api.gitcode.com/", "https://gitcode.com/", 1)}
        _canonical_owner(item, owner, repo, str(actual))
    else:
        _verify_repository(item.get("repository"), owner, repo)
    return actual


def prepare_boards(
    token: str, owner: str, repo: str, add: tuple[str, ...], remove: tuple[str, ...] = ()
) -> Callable[[int], None] | None:
    if not add and not remove:
        return None
    if any(not title.strip() for title in (*add, *remove)) or set(add).intersection(remove):
        raise click.UsageError("Specify nonempty, nonconflicting organization Kanban titles.")
    from ..services.project_links import prepare_projects  # noqa: PLC0415

    return prepare_projects(token, owner, repo, "issue", add, remove)


def apply_boards(
    apply: Callable[[int], None], item: Any, owner: str, repo: str, number: str | None = None, *, written: bool
) -> None:
    try:
        target = verify_issue(item, owner, repo, number)
        apply(target)
    except (GCError, click.ClickException, ValueError) as exc:
        state = "The issue write may already have succeeded. " if written else ""
        raise click.ClickException(
            f"{state}Kanban updates were not fully confirmed for {owner}/{repo}. "
            f"Inspect the issue and boards before retrying; no rollback attempted. {exc}"
        ) from exc


@dataclass
class IssueUploads:
    service: IssueService
    owner: str
    repo: str
    paths: tuple[str, ...]
    uploaded_body: str | None = None

    def __post_init__(self) -> None:
        from ..services.attachments import MAX_FILES  # noqa: PLC0415

        if len(self.paths) > MAX_FILES or any(not path.strip() for path in self.paths):
            raise click.UsageError(f"Specify up to {MAX_FILES} nonempty attachment paths.")

    def verify_repository(self) -> None:
        item = RepoService(self.service.client).get(self.owner, self.repo)
        keys = ("full_name", "full_path", "path_with_namespace")
        if not isinstance(item, dict):
            raise click.ClickException("GitCode did not confirm the attachment repository.")
        paths = [item[k] for k in keys if isinstance(item.get(k), str)]
        namespace = item.get("namespace")
        if isinstance(namespace, dict) and namespace.get("path") and item.get("path"):
            paths.append(f"{namespace['path']}/{item['path']}")
        if not any(path.replace(" / ", "/").lower() == f"{self.owner}/{self.repo}".lower() for path in paths):
            raise click.ClickException("GitCode did not confirm the attachment repository.")
        _verify_repository(item, self.owner, self.repo)

    def append(self, body: str | None, current: dict | None = None) -> str:
        from ..services.attachments import attach_files  # noqa: PLC0415

        if body is None and current is not None:
            body = current.get("body", current.get("description"))
            if not isinstance(body, str):
                raise click.ClickException("Cannot verify the current body; no attachment uploaded.")
        self.uploaded_body = attach_files(self.service.client, self.owner, self.repo, body or "", self.paths)
        safe_echo("Attachments uploaded. Files may remain if a later operation fails; no automatic rollback.", err=True)
        return self.uploaded_body
