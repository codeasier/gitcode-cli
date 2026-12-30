"""GitCode v5 organization dashboards (AtomGit endpoints 204, 244–246, 248, 313)."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from typing import Any

from ..errors import APIError
from ..rest_api import fetch, request_body
from .dashboards import _project, _valid_text, dashboard_rows

SLUG = r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}"
MAX_ROWS = 10000
Row = dict[str, Any]


class ProjectService:
    def __init__(self, owner: str, token: str):
        if not re.fullmatch(SLUG, owner):
            raise APIError("Use a single organization slug for --owner. Personal projects and @me are unavailable.")
        self.owner = owner
        self.token = token

    def _request(self, route: str, query: dict[str, str], method: str = "GET", data: Any = None) -> Any:
        body = request_body(json.dumps(data).encode(), {}, self.token) if data is not None else None
        (page,) = fetch(
            f"org/{self.owner}/kanban/{route}",
            "v5",
            method,
            self.token,
            (),
            query,
            body,
            paginate=False,
            strict_json=True,
            allow_empty_200=method == "PUT" and route.endswith("/state"),
        )
        if page.status != 200 or (method != "GET" and page.data not in (None, {})):
            raise APIError("Unexpected dashboard response. Verify remote state before retrying a write.")
        return page.data

    def boards(self, closed: bool, size: int = 100, *, require_complete: bool = False) -> Iterator[Row]:
        query = {} if closed else {"status": "0"}
        if not self.token:
            query["visibility"] = "1"
        seen: set[str] = set()
        numbers: set[int] = set()
        counts: tuple[int, int] | None = None
        closed_seen = 0
        for page in range(1, MAX_ROWS // size + 2):
            body = self._request("list", {**query, "page": str(page), "per_page": str(size)})
            rows = _project(body, size, public_only=not self.token)
            total = body["all_count" if closed else "open_count"]
            if require_complete:
                current = (body["open_count"], body["close_count"])
                if (
                    sum(current) != body["all_count"]
                    or (counts is not None and counts != current)
                    or total > MAX_ROWS
                    or len(seen) + len(rows) > total
                    or (not rows and len(seen) != total)
                ):
                    raise APIError("Incomplete or changed organization dashboard list; cannot resolve titles safely.")
                counts = current
            if not rows:
                return
            for row in rows:
                if row["iid"] <= 0 or row["iid"] in numbers or row["id"] in seen or (not closed and row["status"]):
                    raise APIError("Ambiguous or unexpected dashboard in organization list.")
                seen.add(row["id"])
                numbers.add(row["iid"])
                closed_seen += row["status"]
            if require_complete and len(seen) == total and closed and closed_seen != body["close_count"]:
                raise APIError("Inconsistent dashboard status counts; cannot resolve titles safely.")
            yield from rows
            if len(seen) >= total:
                return
        raise APIError("Dashboard pagination limit exceeded.")

    def resolve(self, number: int) -> str:
        # A gh project number is organization-local. Never send it as the global ID.
        for row in self.boards(True):
            if row["iid"] == number:
                if not re.fullmatch(r"[1-9][0-9]*", row["id"]):
                    raise APIError("Expected a numeric GitCode dashboard ID.")
                return row["id"]
        raise APIError("No visible dashboard with this number in the specified organization.")

    def view(self, number: int) -> Row:
        board_id = self.resolve(number)
        data = self._request(f"{board_id}/detail", {})
        if (
            not isinstance(data, dict)
            or data.get("id") != board_id
            or (data.get("iid") is not None and (type(data["iid"]) is not int or data["iid"] != number))
        ):
            raise APIError("Dashboard detail does not match the selected project.")
        (board,) = dashboard_rows([{**data, "iid": number}], public_only=not self.token)
        if not isinstance(data.get("description"), str):
            raise APIError("Malformed dashboard description.")
        return {**board, "description": data["description"]}

    def _item_rows(self, board_id: str, size: int) -> Iterator[Row]:
        seen: set[int] = set()
        for page in range(1, MAX_ROWS // size + 2):
            rows = self._request(f"{board_id}/item_list", {"page": str(page), "per_page": str(size)})
            if not isinstance(rows, list) or len(rows) > size:
                raise APIError("Invalid dashboard item page.")
            if not rows:
                return
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or any(type(row.get(k)) is not int or row[k] <= 0 for k in ("id", "number"))
                    or row["id"] in seen
                    or row.get("source_type") not in ("issue", "merge_request")
                    or not _valid_text(row.get("title"))
                    or not isinstance(row.get("repo"), dict)
                    or not _valid_text(row["repo"].get("full_name"))
                ):
                    raise APIError("Malformed or repeated dashboard item.")
                seen.add(row["id"])
            if len(seen) > MAX_ROWS:
                raise APIError("Dashboard item pagination limit exceeded.")
            yield from rows
        raise APIError("Dashboard item pagination limit exceeded.")

    def items(
        self,
        board_id: str,
        size: int = 100,
        fields: tuple[str, ...] = (),
        filters: tuple[tuple[str, str, bool], ...] = (),
    ) -> Iterator[Row]:
        for row in self._item_rows(board_id, size):
            if not all(_matches(row, key, value) != negate for key, value, negate in filters):
                continue
            item = {
                **{k: row[k] for k in ("id", "number", "title", "source_type")},
                "repo": row["repo"]["full_name"],
            }
            if fields:
                item["fields"] = _field_values(row.get("values"), fields)
            yield item

    def fields(self, number: int) -> list[Row]:
        # Endpoint 204 exposes values, not definitions. Never infer empty columns or server IDs.
        seen: dict[str, str] = {}
        for row in self._item_rows(self.resolve(number), 100):
            for field in _entries(row.get("values")):
                name, kind = field["field_name"], field.get("field_type")
                if not isinstance(kind, str) or not _valid_text(kind) or seen.setdefault(name, kind) != kind:
                    raise APIError("Missing or conflicting dashboard field type.")
        return [{"id": f"name:{name}", "name": name, "type": kind} for name, kind in seen.items()]

    def set_state(self, number: int, undo: bool) -> None:
        self._request(f"{self.resolve(number)}/state", {}, "PUT", {"state": "open" if undo else "closed"})

    def add(self, number: int, url: str) -> None:
        match = re.fullmatch(
            rf"https://gitcode\.com/{re.escape(self.owner)}/({SLUG})/(issues|pulls)/([1-9][0-9]{{0,17}})/?", url
        )
        if not match:
            raise APIError("Supply a same-organization https://gitcode.com/OWNER/REPO/{issues|pulls}/NUMBER URL.")
        repo, kind, iid = match.groups()
        self.change_link(self.resolve(number), repo, "issue" if kind == "issues" else "pr", int(iid), remove=False)

    def change_link(self, board_id: str, repo: str, kind: str, number: int, *, remove: bool) -> None:
        if (
            not re.fullmatch(r"[1-9][0-9]*", board_id)
            or not re.fullmatch(SLUG, repo)
            or kind not in ("issue", "pr")
            or type(number) is not int
            or number <= 0
        ):
            raise APIError("Invalid dashboard association target.")
        data = {
            "repo": repo,
            "issue_iids": [number] if kind == "issue" else [],
            "pr_iids": [number] if kind == "pr" else [],
        }
        if remove:
            self._request(f"{board_id}/remove_item", {}, "DELETE", [data])
        else:
            self._request(f"{board_id}/add_item", {}, "POST", data)

    def remove(self, number: int, item_id: int) -> None:
        board_id = self.resolve(number)
        for row in self.items(board_id):
            if row["id"] != item_id:
                continue
            owner, _, repo = row["repo"].partition("/")
            if owner != self.owner or not re.fullmatch(SLUG, repo):
                raise APIError("Cannot safely identify the item's repository in this organization.")
            kind = "issue" if row["source_type"] == "issue" else "pr"
            self.change_link(board_id, repo, kind, row["number"], remove=True)
            return
        raise APIError("Item ID not found in the selected dashboard.")


def _entries(values: Any) -> Iterator[Row]:
    if not isinstance(values, list):
        raise APIError("Missing dashboard item field values.")
    seen: set[str] = set()
    for entry in values:
        if not isinstance(entry, dict) or not _valid_text(entry.get("field_name")) or entry["field_name"] in seen:
            raise APIError("Invalid or repeated dashboard field name.")
        seen.add(entry["field_name"])
        yield entry


def _field_values(values: Any, names: tuple[str, ...]) -> Row:
    selected: Row = dict.fromkeys(names)
    for entry in _entries(values):
        name = entry["field_name"]
        if name not in selected:
            continue
        value = entry.get("value")
        if selected[name] is not None or not isinstance(value, dict) or not isinstance(value.get("value"), str):
            raise APIError("Ambiguous or invalid dashboard field value.")
        selected[name] = value["value"]
    return selected


def parse_query(query: str | None) -> tuple[tuple[str, str, bool], ...]:
    if query is None:
        return ()
    try:
        tokens = shlex.split(query)
    except ValueError:
        raise APIError("Unbalanced quoting in --query.") from None
    if not tokens:
        raise APIError("Supply at least one query term.")
    filters = []
    for token in tokens:
        term = token.removeprefix("-")
        key, colon, value = term.partition(":")
        if not colon:
            key, value = "title", term
        key, value = key.casefold(), value.casefold()
        if (
            key not in {"title", "repo", "is", "assignee", "label", "status"}
            or not value.strip()
            or (key == "is" and value not in {"issue", "pr", "open", "closed", "merged"})
            or (key == "assignee" and value.startswith("@"))
        ):
            raise APIError("Unsupported project query. Use title, repo, is, assignee login, label or status.")
        filters.append((key, value, token.startswith("-")))
    return tuple(filters)


def _matches(row: Row, key: str, value: str) -> bool:
    if key == "title":
        return value in row["title"].casefold()
    if key == "repo":
        return value == row["repo"]["full_name"].casefold()
    if key == "is":
        if value in {"issue", "pr"}:
            return row["source_type"] == ("issue" if value == "issue" else "merge_request")
        if row.get("status") not in ("opened", "closed", "merged"):
            raise APIError("Missing or invalid dashboard item state.")
        return row["status"] == ("opened" if value == "open" else value)
    if key == "status":
        names = [e["field_name"] for e in _entries(row.get("values")) if e["field_name"].casefold() == "status"]
        if len(names) > 1:
            raise APIError("Ambiguous Status field.")
        return bool(names and _field_values(row["values"], tuple(names))[names[0]].casefold() == value)
    entries, attr = (row.get("assignees"), "login") if key == "assignee" else (row.get("labels"), "name")
    if not isinstance(entries, list) or any(not isinstance(e, dict) or not _valid_text(e.get(attr)) for e in entries):
        raise APIError("Malformed dashboard item assignees or labels.")
    return any(e[attr].casefold() == value for e in entries)
