from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from ..client import GitCodeClient
from ..errors import APIError


def _people_logins(logins: str) -> str:
    if not isinstance(logins, str) or not all(part.strip() for part in logins.split(",")):
        raise APIError("PR people requests require explicit nonempty account logins.")
    return logins


class PullRequestService:
    def __init__(self, client: GitCodeClient):
        self.client = client

    def list(self, owner: str, repo: str, **params: Any) -> Any | None:
        return self.client.get(f"/repos/{owner}/{repo}/pulls", params=params)

    def get(self, owner: str, repo: str, number: int) -> Any | None:
        return self.client.get(f"/repos/{owner}/{repo}/pulls/{number}")

    def _paginate(self, path: str) -> Any | None:
        per_page = 100
        page = 1
        items: list[Any] = []
        previous: list[Any] | None = None
        while True:
            params: dict[str, Any] = {"page": page, "per_page": per_page}
            result = self.client.get(path, params=params)
            if not isinstance(result, list):
                if result is None and page == 1 and not items:
                    return None
                raise APIError(f"Unexpected pagination response for {path} page {page}")
            if previous is not None and result == previous:
                raise APIError(f"Repeated pagination response for {path} page {page}")
            items.extend(result)
            if len(result) < per_page:
                return items
            if page >= 100:
                raise APIError(f"Pagination limit exceeded for {path}")
            previous = result
            page += 1

    def list_issues(self, owner: str, repo: str, number: int) -> Any | None:
        return self._paginate(f"/repos/{owner}/{repo}/pulls/{number}/issues")

    def list_files(self, owner: str, repo: str, number: int) -> Any | None:
        # This endpoint returns one collection and has no documented pagination parameters.
        path = f"/repos/{owner}/{repo}/pulls/{number}/files"
        result = self.client.get(path)
        if result is not None and not isinstance(result, list):
            raise APIError(f"Unexpected changed files response for {path}")
        return result

    def create(self, owner: str, repo: str, **data: Any) -> Any | None:
        return self.client.post(f"/repos/{owner}/{repo}/pulls", json={k: v for k, v in data.items() if v is not None})

    def update(self, owner: str, repo: str, number: int, **data: Any) -> Any | None:
        return self.client.patch(
            f"/repos/{owner}/{repo}/pulls/{number}", json={k: v for k, v in data.items() if v is not None}
        )

    def merge(self, owner: str, repo: str, number: int, **data: Any) -> Any | None:
        return self.client.put(
            f"/repos/{owner}/{repo}/pulls/{number}/merge", json={k: v for k, v in data.items() if v is not None}
        )

    def add_assignees(self, owner: str, repo: str, number: int, logins: str) -> Any | None:
        return self.client.post(
            f"/repos/{owner}/{repo}/pulls/{number}/assignees", json={"assignees": _people_logins(logins)}
        )

    def add_labels(self, owner: str, repo: str, number: int, names: list[str]) -> Any | None:
        if (
            not isinstance(names, list)
            or not names
            or any(
                not isinstance(name, str)
                or not name.strip()
                or any(ord(character) < 32 or ord(character) == 127 for character in name)
                for name in names
            )
        ):
            raise APIError("PR label additions require explicit nonempty label names.")
        # This endpoint documents a JSON array, not the object used by generic PR PATCH.
        payload: Any = names
        return self.client.post(f"/repos/{owner}/{repo}/pulls/{number}/labels", json=payload)

    def remove_label(self, owner: str, repo: str, number: int, name: str) -> Any | None:
        if (
            not isinstance(name, str)
            or not name.strip()
            or "," in name
            or name in {".", ".."}
            or any(ord(character) < 32 or ord(character) == 127 for character in name)
        ):
            raise APIError("PR label removal requires one explicit unambiguous label name.")
        return self.client.delete(f"/repos/{owner}/{repo}/pulls/{number}/labels/{quote(name, safe='')}")

    def remove_assignees(self, owner: str, repo: str, number: int, logins: str) -> Any | None:
        return self.client.delete(
            f"/repos/{owner}/{repo}/pulls/{number}/assignees", params={"assignees": _people_logins(logins)}
        )

    def add_reviewers(self, owner: str, repo: str, number: int, logins: str) -> Any | None:
        return self.client.post(
            f"/repos/{owner}/{repo}/pulls/{number}/reviewers", json={"reviewers": _people_logins(logins), "add": True}
        )

    def remove_reviewers(self, owner: str, repo: str, number: int, logins: str) -> Any | None:
        return self.client.delete(
            f"/repos/{owner}/{repo}/pulls/{number}/reviewers", json={"reviewers": _people_logins(logins)}
        )

    def comment(
        self, owner: str, repo: str, number: int, body: str, path: str | None = None, position: int | None = None
    ) -> Any | None:
        payload: dict[str, Any] = {"body": body, "path": path, "position": position}
        return self.client.post(
            f"/repos/{owner}/{repo}/pulls/{number}/comments", json={k: v for k, v in payload.items() if v is not None}
        )

    def review(self, owner: str, repo: str, number: int, body: str | None = None, force: bool = False) -> Any | None:
        payload = {"body": body, "force": force}
        filtered_payload = {k: v for k, v in payload.items() if v is not None}
        return self.client.post(f"/repos/{owner}/{repo}/pulls/{number}/review", json=filtered_payload)

    def reply(self, owner: str, repo: str, number: int, discussion_id: str, body: str) -> Any | None:
        return self.client.post(
            f"/repos/{owner}/{repo}/pulls/{number}/discussions/{discussion_id}/comments", json={"body": body}
        )

    def list_comments(self, owner: str, repo: str, number: int) -> Any | None:
        return self._paginate(f"/repos/{owner}/{repo}/pulls/{number}/comments")

    def list_comments_page(self, owner: str, repo: str, number: int, **params: Any) -> Any | None:
        """Read one comments page without the legacy method's eager pagination."""
        return self.client.get(f"/repos/{owner}/{repo}/pulls/{number}/comments", params=params)

    def list_commits(self, owner: str, repo: str, number: int) -> Any | None:
        return self._paginate(f"/repos/{owner}/{repo}/pulls/{number}/commits")

    def list_commits_page(self, owner: str, repo: str, number: int, **params: Any) -> Any | None:
        """Read one commits page; callers own pagination and result validation."""
        return self.client.get(f"/repos/{owner}/{repo}/pulls/{number}/commits", params=params)

    def structured_diff(self, owner: str, repo: str, number: int) -> Any | None:
        """Read the raw files.json envelope, distinct from files and text diff."""
        return self.client.get(f"/repos/{owner}/{repo}/pulls/{number}/files.json")

    def update_comment(self, owner: str, repo: str, comment_id: int, body: str) -> Any | None:
        return self.client.patch(f"/repos/{owner}/{repo}/pulls/comments/{comment_id}", json={"body": body})

    def delete_comment(self, owner: str, repo: str, comment_id: int) -> Any | None:
        return self.client.delete(f"/repos/{owner}/{repo}/pulls/comments/{comment_id}")

    def patch(self, owner: str, repo: str, number: int) -> str:
        response = self.client.request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{number}/patch",
            accept="text/plain",
            response_format="text",
        )
        if response is None or response == "":
            return ""
        if not isinstance(response, str) or not re.match(r"From (?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64}) ", response):
            raise APIError("GitCode did not return a mail-format pull request patch.")
        return response

    def diff(self, owner: str, repo: str, number: int) -> str:
        response = self.client.request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{number}/diff",
            accept="text/plain",
            response_format="text",
        )
        return response or ""
