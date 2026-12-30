"""Read a bounded account snapshot. No notification is marked as read."""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import APIError
from ..personal_pr_status import personal_status
from ..repo_read import bounded_json_response


@dataclass(frozen=True)
class StatusRow:
    repository: str | None
    text: str


def _page(token: str, path: str, **filters: str):
    params = {"page": "1", "per_page": "100", **filters}
    body, _, _ = bounded_json_response("Issue status", path, params, token, (path, *params, *params.values()))
    return body


def _repository(row: dict, *, optional: bool = False) -> str | None:
    repo = row.get("repository")
    if optional and repo is None:
        return None
    path = repo.get("full_name") if isinstance(repo, dict) else None
    if not isinstance(path, str) or not path.isprintable():
        raise APIError("Invalid repository in account status.")
    parts = [part.strip() for part in path.split("/")]
    if len(parts) < 2 or not all(parts):
        raise APIError("Missing repository path in account status.")
    return "/".join(parts)


def account_status(token: str) -> dict[str, list[StatusRow]]:
    if not token:
        raise APIError("Account status requires authentication. Run 'gc auth login'.")
    issues = _page(token, "/user/issues", filter="assigned", state="open", sort="updated_at", direction="desc")
    if not isinstance(issues, list) or len(issues) > 100:
        raise APIError("Invalid assigned issue page.")
    groups: dict[str, list[StatusRow]] = {"Assigned Issues": []}
    for issue in issues:
        if not isinstance(issue, dict) or issue.get("state") not in ("open", "opened"):
            raise APIError("Invalid assigned issue.")
        number, title = issue.get("number"), issue.get("title")
        if type(number) not in (str, int) or not str(number) or not isinstance(title, str):
            raise APIError("Invalid assigned issue identity or title.")
        groups["Assigned Issues"].append(StatusRow(_repository(issue), f"#{number} {title}"))
    for heading, scope in (("Assigned Pull Requests", "assigned_to_me"), ("Review Requests", "need_my_review")):
        _, rows = personal_status(token, scope, None)
        groups[heading] = [StatusRow(row.repository, f"#{row.number} {row.title}") for row in rows]
    groups["Unread Mentions"] = []
    groups["Repository Activity (unread issue and PR notifications)"] = []
    for kind in ("mention", "issue", "pull_request"):
        page = _page(token, "/notifications", state="unread", type=kind)
        items = page.get("list") if isinstance(page, dict) else None
        if not isinstance(items, list) or type(page.get("total")) is not int or len(items) != min(100, page["total"]):
            raise APIError("Invalid account notification page.")
        for item in items:
            if (
                not isinstance(item, dict)
                or item.get("type") != kind
                or item.get("unread") is not True
                or not isinstance(item.get("content"), str)
            ):
                raise APIError("Invalid unread notification.")
            mention = kind == "mention"
            key = "Unread Mentions" if mention else "Repository Activity (unread issue and PR notifications)"
            groups[key].append(StatusRow(_repository(item, optional=mention), item["content"]))
    return groups
