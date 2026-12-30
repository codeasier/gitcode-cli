"""Prepare exact organization board associations before an issue or PR mutation."""

from __future__ import annotations

import re
from collections.abc import Callable

from ..errors import APIError, GCError
from .projects import SLUG, ProjectService


def prepare_projects(
    token: str, owner: str, repo: str, kind: str, add: tuple[str, ...], remove: tuple[str, ...]
) -> Callable[[int], None]:
    """Resolve every title first, then apply additions before removals to one repository-local number."""
    if not add and not remove:
        return lambda _number: None
    if not isinstance(token, str) or not token.strip():
        raise APIError("Authenticate with gc before changing project associations.")
    if kind not in ("issue", "pr") or not all(isinstance(s, str) and re.fullmatch(SLUG, s) for s in (owner, repo)):
        raise APIError("Project associations require a single organization, repository slug and issue or pr target.")
    if not isinstance(add, tuple) or not isinstance(remove, tuple):
        raise APIError("Supply project titles as separate values.")
    titles = add + remove
    if any(
        not isinstance(title, str) or not title.strip() or not title.isprintable() or "[REDACTED]" in title
        for title in titles
    ):
        raise APIError("Use exact, nonempty printable project titles.")
    wanted = set(titles)
    if len(wanted) != len(titles):
        raise APIError("Duplicate or conflicting project titles; specify each title only once.")

    service = ProjectService(owner, token)
    matches: dict[str, str] = {}
    # Include closed boards: another board with the same title makes the request ambiguous.
    for board in service.boards(closed=True, require_complete=True):
        title = board["name"]
        if title not in wanted:
            continue
        if title in matches:
            raise APIError(f"Ambiguous project title at position {titles.index(title) + 1} in the organization.")
        if not re.fullmatch(r"[1-9][0-9]*", board["id"]):
            raise APIError("Invalid project ID in the organization dashboard list.")
        matches[title] = board["id"]
    for index, title in enumerate(titles, 1):
        if title not in matches:
            raise APIError(f"No matching visible organization project for title at position {index}.")

    def apply(number: int) -> None:
        if type(number) is not int or number <= 0:
            raise APIError("Expected a positive issue or PR number; no project links changed.")
        for index, title in enumerate(titles):
            removing = index >= len(add)
            try:
                service.change_link(matches[title], repo, kind, number, remove=removing)
            except GCError as exc:
                status = exc.status_code if isinstance(exc, APIError) else None
                action = "remove" if removing else "add"
                raise APIError(
                    f"Project update for {kind} #{number} stopped: {index}/{len(titles)} changes confirmed; "
                    f"{action} at position {index + 1} unconfirmed. Later changes were not attempted. "
                    "No rollback; verify the issue or PR and its project links before retrying. "
                    f"{exc}",
                    status,
                ) from exc

    return apply
