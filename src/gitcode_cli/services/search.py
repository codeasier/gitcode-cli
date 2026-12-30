"""GitCode v5 keyword search. All three documented endpoints return arrays, not envelopes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..client import GitCodeClient
from ..errors import APIError
from ..repo_read import bounded_json, validate_target

# The page ceilings are endpoint-specific; keep per_page fixed across pages
# so a non-multiple --limit does not change the offset of the last request.
PAGE_SIZES = {"repositories": 20, "issues": 50, "users": 50}
MAX_PAGES = 100


class SearchDetails:
    """Fetch missing search fields from validated repository paths only."""

    def __init__(self, token: str):
        self.token = token
        self.remaining = 30

    def issues(self, path, state, sort, order, limit, matches):
        """The repository list supports a missing keyword; the global issue index does not."""
        owner, name = path.split("/")
        validate_target(owner, name, None)
        seen = set()
        rows = []
        for page in range(1, 6):
            params = {
                "page": str(page),
                "per_page": "50",
                "state": state or "all",
                "sort": "updated" if sort == "last_push_at" else "created",
                "direction": order or "desc",
            }
            data = bounded_json(
                "Issue status", f"/repos/{path}/issues", params, self.token, (owner, name, *params.values())
            )
            if not isinstance(data, list) or len(data) > 50:
                raise APIError("Invalid repository issue page.")
            for item in data:
                number = item.get("number") if isinstance(item, dict) else None
                if type(number) not in (str, int) or not str(number) or str(number) in seen:
                    raise APIError("Invalid or overlapping repository issue page.")
                seen.add(str(number))
                repository = item.get("repository")
                if not isinstance(repository, dict) or repository.get("full_name") != path:
                    raise APIError("Issue did not confirm the requested repository.")
                if matches is None or matches(item):
                    rows.append(item)
                if len(rows) == limit:
                    return rows
            if len(data) < 50:
                return rows
        raise APIError("Repository issue scan reached 5 pages. Add a keyword or reduce --limit.")

    def _endpoint(self, path: str, resource: str, number: object) -> str:
        if not isinstance(path, str) or path.count("/") != 1:
            raise APIError("Cannot verify the search repository path.")
        owner, name = path.split("/")
        validate_target(owner, name, None)
        endpoint = f"/repos/{path}"
        if resource != "repositories":
            if resource not in ("issues", "pulls") or type(number) not in (int, str):
                raise APIError("Invalid search result identity.")
            if not str(number).isascii() or not str(number).isalnum() or len(str(number)) > 32:
                raise APIError("Invalid issue or PR number in search results.")
            endpoint += f"/{resource}/{number}"
        return endpoint

    def _consume(self) -> None:
        if not self.remaining:
            raise APIError("Search reached the 30-detail request limit. Narrow the query or reduce --limit.")
        self.remaining -= 1

    def comments(self, path, resource, number):
        endpoint = self._endpoint(path, resource, number) + "/comments"
        seen = set()
        for page in (1, 2):
            self._consume()
            params = {"page": str(page), "per_page": "50"}
            rows = bounded_json("Issue comments", endpoint, params, self.token, (endpoint, *params.values()))
            if not isinstance(rows, list) or len(rows) > 50:
                raise APIError("Invalid search comment page.")
            for row in rows:
                identity = row.get("id") if isinstance(row, dict) else None
                if type(identity) not in (str, int) or not str(identity) or str(identity) in seen:
                    raise APIError("Invalid or overlapping search comment pages.")
                seen.add(str(identity))
                yield row
                replies = row.get("reply") if resource == "pulls" else None
                if replies is not None:
                    if not isinstance(replies, list) or not all(isinstance(reply, dict) for reply in replies):
                        raise APIError("Invalid PR comment replies.")
                    yield from replies
            if len(rows) < 50:
                return
        raise APIError("Cannot verify a negative match within 2 comment pages. Narrow the search.")

    def get(self, path: str, resource: str, number: object = None) -> dict:
        endpoint = self._endpoint(path, resource, number)
        self._consume()
        row = bounded_json(
            "PR detail" if resource == "pulls" else "Issue status" if resource == "issues" else "Release metadata",
            endpoint,
            {},
            self.token,
            (*path.split("/"), str(number)),
        )
        if not isinstance(row, dict):
            raise APIError("Invalid search detail response.")
        if resource == "repositories":
            if row.get("full_name") != path:
                raise APIError("Repository detail did not confirm the search result.")
        elif str(row.get("number")) != str(number):
            raise APIError("Detail did not confirm the search result number.")
        return row


class SearchService:
    def __init__(self, client: GitCodeClient):
        self.client = client

    def search(
        self, resource: str, keyword: str, limit: int, *, matches: Callable[[dict], bool] | None = None, **filters: Any
    ) -> list[dict]:
        if resource not in PAGE_SIZES:
            raise ValueError("Unknown GitCode search resource")
        if not keyword.strip() or not 1 <= limit <= PAGE_SIZES[resource] * MAX_PAGES:
            raise ValueError("Search keyword or result limit is out of range")
        params = {k: v for k, v in filters.items() if v is not None}
        per_page = PAGE_SIZES[resource] if matches else min(limit, PAGE_SIZES[resource])
        rows: list[dict] = []
        seen: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            data = self.client.get(
                f"/search/{resource}", params={**params, "q": keyword, "page": page, "per_page": per_page}
            )
            if not isinstance(data, list) or len(data) > per_page:
                raise APIError("Unexpected GitCode search response; expected a page of results.")
            for item in data:
                if not isinstance(item, dict) or type(item.get("id")) not in (int, str) or not str(item["id"]):
                    raise APIError("Missing identity in GitCode search result.")
                if resource == "repositories" and params.get("fork") == "false":
                    # The two published schemas use a boolean and an integer, respectively.
                    fork = item.get("fork")
                    if not (fork is False or (type(fork) is int and fork == 0)):
                        raise APIError("GitCode did not confirm a non-fork repository; no results displayed.")
                identity = str(item["id"])
                if identity in seen:
                    raise APIError("GitCode returned overlapping search pages; repeat the search.")
                seen.add(identity)
                if len(rows) < limit and (matches is None or matches(item)):
                    rows.append(item)
            if len(data) < per_page or len(rows) >= limit:
                break
        else:
            raise APIError(f"Search reached the {MAX_PAGES}-page limit. Narrow the keyword.")
        return rows[:limit]


# Use the documented default pp as a conservative page size, not an alleged
# AtomGit maximum. The page ceiling for this endpoint is imposed locally.
PULL_PAGE_SIZE = 10
MAX_PULL_RESULTS = PULL_PAGE_SIZE * MAX_PAGES


def _pull_page(body: Any, page: int, per_page: int) -> tuple[list[Any], int]:
    if not isinstance(body, dict):
        raise APIError("Expected a GitCode pull request search page.")
    response_page, size, total, pages = (body.get(key) for key in ("page_num", "page_size", "total", "page_count"))
    if (
        type(response_page) is not int
        or response_page != page
        or type(size) is not int
        or size != per_page
        or type(total) is not int
        or total < 0
        or type(pages) is not int
        or pages != (total + per_page - 1) // per_page
    ):
        raise APIError("Invalid GitCode pull request search pagination metadata.")
    content = body.get("content")
    expected = min(per_page, max(0, total - per_page * (page - 1)))
    if not isinstance(content, list) or len(content) != expected:
        raise APIError("Incomplete or malformed GitCode pull request search page.")
    return content, pages


def _pull_identity(item: Any) -> tuple[str, str | int]:
    if isinstance(item, dict):
        identity = item.get("id")
        if isinstance(identity, str) and identity:
            return ("", identity)
        # The typed search contract allows id to be null.
        repo = item.get("path_with_namespace")
        number = item.get("iid")
        if isinstance(repo, str) and repo and type(number) is int and number > 0:
            return (repo, number)
    raise APIError("Missing identity in GitCode pull request search result.")


def search_pulls(
    client: GitCodeClient,
    keyword: str,
    limit: int,
    *,
    sort: str | None = None,
    order: str | None = None,
    matches: Callable[[dict], bool] | None = None,
) -> list[dict]:
    """Call the typed search API, never falling back to a scan or another host."""
    if (not keyword.strip() and (keyword != "" or matches is None)) or not 1 <= limit <= MAX_PULL_RESULTS:
        raise ValueError("Search keyword or result limit is out of range")
    per_page = PULL_PAGE_SIZE if matches else min(limit, PULL_PAGE_SIZE)
    params: dict[str, Any] = {"type": "pullrequest", "pp": per_page}
    if keyword:
        params["q"] = keyword
    params.update({key: value for key, value in (("s", sort), ("o", order)) if value is not None})
    rows: list[dict] = []
    seen: set[tuple[str, str | int]] = set()
    for page in range(1, MAX_PAGES + 1):
        content, pages = _pull_page(client.get("/search", params={**params, "p": page}), page, per_page)
        for item in content:
            identity = _pull_identity(item)
            if identity in seen:
                raise APIError("GitCode returned overlapping pull request search pages; repeat the search.")
            seen.add(identity)
            if len(rows) < limit and (matches is None or matches(item)):
                rows.append(item)
        if page >= pages or len(rows) >= limit:
            break
    else:
        raise APIError(f"PR search reached the {MAX_PAGES}-page limit. Supply a more specific keyword.")
    return rows[:limit]
