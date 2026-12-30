"""Bounded reads of a single default-branch snapshot for local search."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from urllib.parse import quote

from .._redact import redact
from ..errors import APIError
from ..repo_read import bounded_json, validate_target
from ..repo_read_dir import TreeEntry, fetch_page
from ..repo_read_file import _blob_sha, fetch_file

TREE_PAGES = 10
TREE_SIZE = 100
FILE_LIMIT = 30
COMMIT_PAGES = 5
COMMIT_SIZE = 50


def _sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{40}", value):
        raise APIError("Expected a full Git commit SHA.")
    return value.lower()


@dataclass
class RepositorySearch:
    owner: str
    name: str
    token: str = field(repr=False)
    warnings: set[str] = field(default_factory=set, init=False)
    files_read: int = field(default=0, init=False)
    tree_lookups: int = field(default=0, init=False)

    def __post_init__(self):
        validate_target(self.owner, self.name, None)

    @property
    def repository(self) -> dict:
        return {"name": self.name, "nameWithOwner": f"{self.owner}/{self.name}"}

    def _commits(self, page: int, size: int, head: str | None = None) -> list:
        params = {"page": str(page), "per_page": str(size)}
        if head:
            params["sha"] = head
        rows = bounded_json(
            "Commit comparison",
            f"/repos/{self.owner}/{self.name}/commits",
            params,
            self.token,
            (self.owner, self.name, *params.values()),
        )
        if not isinstance(rows, list) or len(rows) > size or not all(isinstance(row, dict) for row in rows):
            raise APIError("Invalid repository commit page.")
        return rows

    def commits(self) -> Iterator[dict]:
        seen: set[str] = set()
        head = None
        for page in range(1, COMMIT_PAGES + 1):
            rows = self._commits(page, COMMIT_SIZE, head)
            for row in rows:
                sha = _sha(row.get("sha"))
                if sha in seen:
                    raise APIError("Overlapping repository commit pages.")
                seen.add(sha)
                head = head or sha
                commit = row.get("commit")
                if not isinstance(commit, dict) or not isinstance(commit.get("message"), str):
                    raise APIError("Invalid repository commit message.")
                if redact(str(row), self.token) != str(row):
                    raise APIError("Refusing to display sensitive commit data.")
                yield {
                    "sha": sha,
                    "repository": self.repository,
                    "url": f"https://gitcode.com/{self.owner}/{self.name}/commit/{sha}",
                    **{key: row.get(key) for key in ("author", "committer", "commit", "parents")},
                }
            if len(rows) < COMMIT_SIZE:
                return
        self.warnings.add(f"commit scan truncated at {COMMIT_PAGES} pages")

    def commit_tree(self, row: dict) -> str:
        tree = row["commit"].get("tree")
        if tree is None:
            if self.tree_lookups >= 10:
                raise APIError("Reached the 10 commit-detail lookup limit for --tree. Narrow the search.")
            self.tree_lookups += 1
            sha = _sha(row["sha"])
            detail = bounded_json(
                "Commit comparison",
                f"/repos/{self.owner}/{self.name}/commits/{sha}",
                {},
                self.token,
                (self.owner, self.name, sha),
            )
            if not isinstance(detail, dict) or _sha(detail.get("sha")) != sha:
                raise APIError("Commit detail did not confirm the requested SHA.")
            commit = detail.get("commit")
            tree = commit.get("tree") if isinstance(commit, dict) else None
        value = tree.get("sha") if isinstance(tree, dict) else None
        if not isinstance(value, str) or not re.fullmatch("[0-9a-fA-F]{40}", value):
            raise APIError("Cannot verify commit.tree.sha for --tree.")
        return value.lower()

    def tree(self) -> Iterator[tuple[str, TreeEntry]]:
        rows = self._commits(1, 1)
        if not rows:
            return
        head = _sha(rows[0].get("sha"))
        pending: deque[tuple[str | None, int]] = deque([(None, 1)])
        seen: set[str] = set()
        for _ in range(TREE_PAGES):
            if not pending:
                return
            directory, page = pending.popleft()
            entries = fetch_page(self.owner, self.name, directory, head, page, TREE_SIZE, self.token)
            if len(entries) == TREE_SIZE:
                pending.appendleft((directory, page + 1))
            for entry in entries:
                if entry.path in seen:
                    raise APIError("Overlapping repository tree pages.")
                seen.add(entry.path)
                if entry.kind == "tree":
                    pending.append((entry.path, 1))
                elif entry.mode in ("100644", "100755"):
                    yield head, entry
        if pending:
            self.warnings.add(f"tree scan truncated at {TREE_PAGES} pages across all directories")

    def blob(self, head: str, entry: TreeEntry) -> bytes | None:
        if self.files_read >= FILE_LIMIT:
            self.warnings.add(f"content scan truncated at {FILE_LIMIT} files")
            return None
        self.files_read += 1
        try:
            raw = fetch_file(self.owner, self.name, entry.path, head, self.token)
        except APIError as exc:
            # The shared bounded reader rejects oversized responses before decoding.
            if str(exc) not in {
                "Contents response exceeds the 2 MiB limit.",
                "Invalid file size or file exceeds the 1 MiB limit.",
            }:
                raise
            self.warnings.add("skipped files outside the Contents size limits")
            return None
        if _blob_sha(raw) != entry.sha.lower():
            raise APIError("Contents did not match the pinned tree blob.")
        return raw

    def text(self, raw: bytes) -> str | None:
        try:
            if b"\0" not in raw:
                return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
        self.warnings.add("skipped binary or non-UTF-8 files")
        return None

    def code_result(self, head: str, entry: TreeEntry, fragment: str) -> dict:
        return {
            "path": entry.path,
            "repository": self.repository,
            "sha": entry.sha,
            "url": f"https://gitcode.com/{self.owner}/{self.name}/blob/{head}/{quote(entry.path)}",
            "textMatches": [{"fragment": fragment}],
        }
